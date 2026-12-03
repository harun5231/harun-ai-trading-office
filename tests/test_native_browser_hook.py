"""Exercise the additive hook, including the actual sanitized native ask AST locally."""
import ast
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from datetime import datetime, timezone
from contextlib import contextmanager

from agent.native_browser_hook import DelegatedDOMBridge, install_native_bridge


class NotSubmitted(Exception):pass
class OutcomeUnknown(Exception):pass


class Composer:
 def __init__(self,bridge):self.bridge=bridge;self.value=''
 def input_value(self):return self.value
 def fill(self,value,**kwargs):self.value=value


class Button:
 def __init__(self,bridge):self.bridge=bridge
 def is_enabled(self):return True
 def click(self,**kwargs):
  b=self.bridge;b.clicks+=1
  b.messages.append({'role':'native_user_role','text':b.composer.value,'attachments':[]})
  b.composer.value=''
  text=b.initial if b.clicks==1 else b.final
  b.messages.append({'role':'native_assistant_role','text':text,'complete':True,'id':'native-'+str(b.clicks)})
  if b.after_click:b.after_click(b)


class Page:
 def __init__(self,bridge):self.bridge=bridge;self.url='https://fixture.invalid/chat/owned'
 def wait_for_timeout(self,milliseconds):self.bridge.current+=milliseconds/1000


class Bridge:
 def __init__(self,initial='BTCUSDT needs clarification',final='FINAL_NATIVE_REPLY BTCUSDT'):
  self.initial,self.final=initial,final;self.current=0.0;self.clock=lambda:self.current
  self.timeout=90;self.operation_deadline=None;self._operation_contract=None
  self._dom_contract=SimpleNamespace(composer='native-composer',send='native-send')
  self.page=Page(self);self.composer=Composer(self);self.button=Button(self)
  self.uploaded_names=[];self.messages=[];self.clicks=0;self.fresh_calls=0;self.after_click=None
 def status(self):return 'CONNECTED'
 def _fresh_conversation(self):self.fresh_calls+=1;self.messages=[];return self.composer
 def _upload(self,*args):return []
 def _timeout(self,_):return 5000
 def _until(self,seconds):return min(self.current+seconds,self.operation_deadline)
 def _visible(self,selector):return [self.composer] if selector=='native-composer' else [self.button]
 def _turns(self):return copy.deepcopy(self.messages)
 def _answer(self,prompt,attachment_names=()):
  rows=self._turns()
  if len(rows)!=2 or rows[0]['text']!=prompt or rows[1]['complete'] is not True:return None
  return rows[1]['text']
 def ask(self,payload,dispatch_check,*,chart_images=(),chart_evidence=(),deadline=None,receipt_callback=None):
  self.operation_deadline=deadline;self._operation_contract=self._dom_contract
  sent=False
  try:
   composer=self._fresh_conversation();composer.fill(payload['prompt'])
   if dispatch_check() is not True:raise NotSubmitted('ROBOT_OFF')
   sent=True;self.button.click()
   previous=None;stable=0
   until=self._until(self.timeout)
   while self.clock()<until:
    answer=self._answer(payload['prompt'],tuple(self.uploaded_names))
    stable=stable+1 if answer is not None and answer==previous else 0
    previous=answer
    if answer is not None and stable>=3:
     result={'output':None,'assistant_text':answer,
      'response_id':'native:'+hashlib.sha256((self.page.url+'\n'+payload['marker']+'\n'+answer).encode()).hexdigest(),
      'chart_evidence':[]}
     if receipt_callback:receipt_callback(result)
     return result
    self.page.wait_for_timeout(250)
   raise OutcomeUnknown()
  except NotSubmitted:
   if sent:raise OutcomeUnknown() from None
   raise
  except Exception:
   if sent:raise OutcomeUnknown() from None
   raise
  finally:self._operation_contract=None


def request():
 return {'operation':'2026-10-19:screening:1','marker':'native_marker',
  'request_sha256':'a'*64,'prompt':'EXACT ORIGINAL USER PROMPT',
  'output_schema':{'required':['symbols']},'context':None}


def client(action='CLARIFY'):
 def run(value):
  decision = ('SCREENING' if value['phase']=='SCREENING' else 'COMPLETE') if action == 'CLARIFY' and value['reply'] == 'FINAL_NATIVE_REPLY BTCUSDT' else action
  return {'schema_version':1,'ok':True,
   **{key:value[key] for key in ('request_id','conversation_id','phase','reply_sha256')},
   'authority':'DIALOGUE_CONTROL_ONLY','trading_authority':False,
   'decision':{'action':decision,'symbols':['BTCUSDT'] if decision=='SCREENING' else [],'question':'Coin mana yang perlu diperjelas?' if decision=='CLARIFY' else ''},
   'needs_followup':decision=='CLARIFY','reason':'DIALOGUE_DECISION'}
 return Mock(request=Mock(side_effect=run))


def native():
 return SimpleNamespace(OutcomeUnknown=OutcomeUnknown,NotSubmitted=NotSubmitted,MAX_ANSWER=65536,
  image_artifacts=Mock(return_value=[]),exact_json=Mock(return_value=None))


class ComposedMaterialGateTests(unittest.TestCase):
 """Replacement metadata is not chart data; setup/review charts stay gated."""
 def harness(self, payload):
  self.directory=tempfile.TemporaryDirectory();self.addCleanup(self.directory.cleanup)
  root=Path(self.directory.name);root.chmod(0o700)
  self.module=native();module=self.module
  module.user_prompt=lambda value:value['prompt']+'\n\n'+value['marker']
  class Room:
   conversation_id='neurobro:existing-daily-room'
   store=SimpleNamespace(root=root)
   @contextmanager
   def operation(self,value):yield self
  class ComposedBridge(Bridge):
   def _turns(self):
    return [{**row,'role':{'native_user_role':'user','native_assistant_role':'assistant'}[row['role']]}
     for row in super()._turns()]
   def ask(self,value,*args,**kwargs):
    copied=copy.deepcopy(value);copied['prompt']=module.user_prompt(value)
    return super().ask(copied,*args,**kwargs)
  count=int(payload.get('context',{}).get('requested_count',1))
  symbols=['RUNEUSDT','TIAUSDT'][:count]
  self.bridge=ComposedBridge(initial='COIN: '+', '.join(symbols))
  def result(value, action, symbols, question=''):
   return {'schema_version':1,'ok':True,
    **{key:value[key] for key in ('request_id','conversation_id','phase','reply_sha256')},
    'authority':'DIALOGUE_CONTROL_ONLY','trading_authority':False,
    'decision':{'action':action,'symbols':symbols,'question':question},
    'needs_followup':False,'reason':'DIALOGUE_DECISION'}
  self.reasoner=Mock(request=Mock(side_effect=lambda value:result(value,'SCREENING',symbols)),
   compose=Mock(side_effect=lambda value:result(value,'PROMPT',[],value['reply'])))
  self.converter=Mock(side_effect=AssertionError('Coin-screening metadata is not market data'))
  self.hook=DelegatedDOMBridge(self.bridge,self.reasoner,native=module,converter=self.converter,
   daily_room=Room(),compose_enabled=True,monotonic=self.bridge.clock,wall_clock=lambda:1793864323.0)

 def test_one_or_two_coin_replacement_composes_and_reads_without_random_charts(self):
  from worker.account_state import screening_contract
  from worker.prompts import REPLACEMENT_SCREENING
  for count in (1,2):
   with self.subTest(count=count):
    _,schema=screening_contract(count)
    value=request();value.update(operation='2026-11-05:robot-v9:0:screening:1:'+str(count),
     prompt=REPLACEMENT_SCREENING.format(count=count),output_schema=schema,
     context={'requested_count':count,'excluded_symbols':['BTCUSDT','ETHUSDT'],
      'replacement_instruction':'Choose different Binance USD-M USDT perpetual coins that are not in excluded_symbols.'})
    self.harness(value);before=copy.deepcopy(value)
    with patch('agent.native_chart_followup.material_dispatch_provenance',
       side_effect=AssertionError('Screening does not have selected-coin charts')) as material:
     result=self.hook.ask(value,lambda:True,deadline=80)
    self.assertEqual(result['output'],{'symbols':['RUNEUSDT','TIAUSDT'][:count]})
    self.assertEqual(self.bridge.clicks,1);self.assertEqual(self.bridge.fresh_calls,1)
    self.assertIn(value['prompt'],self.bridge.messages[0]['text'])
    self.reasoner.compose.assert_called_once();self.reasoner.request.assert_called_once()
    self.assertEqual(self.reasoner.compose.call_args.args[0]['phase'],'COMPOSE_SCREENING')
    self.assertEqual(self.reasoner.request.call_args.args[0]['phase'],'SCREENING')
    self.assertIsNone(self.reasoner.compose.call_args.args[0]['market_context'])
    self.assertIsNone(self.reasoner.request.call_args.args[0]['market_context'])
    self.converter.assert_not_called();material.assert_not_called()
    self.assertEqual(value,before)

 def test_analysis_and_pending_review_still_refuse_missing_or_stale_website_screenshots(self):
  from agent.native_chart_followup import material_dispatch_provenance
  from agent.binance_website_chart import SOURCE
  from agent.native_pending_protocol import REVIEW_SCHEMA
  from tests.test_agent_closed_candles_200 import native_context_200
  from worker.neuroapi import SETUP_SCHEMA_V4
  now=1793864323.0
  for phase in ('ANALYSIS','PENDING_REVIEW'):
   for invalid in ('missing','stale'):
    with self.subTest(phase=phase,invalid=invalid):
     value=request();value.update(context=native_context_200(now),output_schema=SETUP_SCHEMA_V4)
     if phase=='PENDING_REVIEW':
      reference='c'*64
      value.update(operation='pending-review-v1:'+reference[:32]+':1',output_schema=REVIEW_SCHEMA)
      value['context']['pending_review']={'intent_ref':reference,'symbol':'BTCUSDT',
       'entry_created_at':datetime.fromtimestamp(now-18001,timezone.utc).isoformat()}
     self.harness(value)
     charts=[] if invalid=='missing' else [{'source':SOURCE,'symbol':'BTCUSDT','timeframe':tf,
      'captured_at':datetime.fromtimestamp(now-181,timezone.utc).isoformat(),'sha256':'a'*64}
      for tf in ('1h','15m')]
     with patch('agent.native_chart_followup.material_dispatch_provenance',
        wraps=material_dispatch_provenance) as material:
      with self.assertRaises(NotSubmitted):
       self.hook.ask(value,lambda:True,deadline=80,chart_evidence=charts)
     material.assert_called_once()
     self.assertEqual(self.bridge.clicks,0)
     self.reasoner.compose.assert_not_called();self.reasoner.request.assert_not_called()

 def test_rejected_analysis_draft_keeps_operation_material_and_dispatch_bound(self):
  from agent.binance_website_chart import SOURCE
  from agent.dialogue_service import DialogueError
  from agent.native_market_context import convert_native_market_context
  from tests.test_agent_closed_candles_200 import native_context_200
  from worker.neuroapi import SETUP_SCHEMA_V4
  from worker.prompts import ANALYSIS

  now=1793864323.0
  value=request();value.update(operation='2026-11-05:robot-v9:0:analysis-v9:BTCUSDT',
    prompt=ANALYSIS,context=native_context_200(now),output_schema=SETUP_SCHEMA_V4)
  before=copy.deepcopy(value)
  charts=[{'source':SOURCE,'symbol':'BTCUSDT','timeframe':tf,
    'captured_at':datetime.fromtimestamp(now,timezone.utc).isoformat(),'sha256':digest*64}
    for tf,digest in (('1h','1'),('15m','2'))]
  self.harness(value)
  self.converter.side_effect=convert_native_market_context
  self.reasoner.compose.side_effect=DialogueError('DIALOGUE_PRICE_PROPOSAL_REFUSED')
  # The native browser retains ownership of sending and creating its receipt.
  self.bridge.ask=Mock(return_value={'assistant_text':'actual native response'})
  with self.assertLogs('agent.native_browser_hook',level='WARNING') as trace:
   self.hook.ask(value,lambda:True,deadline=80,chart_images=('1h.png','15m.png'),chart_evidence=charts)
  self.reasoner.compose.assert_called_once()
  self.bridge.ask.assert_called_once()
  self.assertIs(self.bridge.ask.call_args.args[0],value)
  self.assertIs(self.bridge.ask.call_args.kwargs['chart_evidence'],charts)
  self.assertIn('DIALOGUE_PRICE_PROPOSAL_REFUSED',trace.output[0])
  cached=self.hook.prompt_cache.read(value)
  self.assertTrue(cached['rendered_prompt'].startswith(ANALYSIS))
  self.assertEqual(cached['rendered_prompt'].count(value['marker']),1)
  self.assertEqual(cached['operation'],value['operation'])
  self.assertEqual(cached['model_request_id'],self.reasoner.compose.call_args.args[0]['request_id'])
  self.assertEqual(value,before)


class TerminalScreeningHookTests(unittest.TestCase):
 harness=ComposedMaterialGateTests.harness
 def test_terminal_screening_ui_stops_as_unknown_after_four_throttled_samples_without_mini_review(self):
  value=request();value['context']={'requested_count':1};self.harness(value)
  self.bridge.after_click=lambda bridge:bridge.messages.__delitem__(slice(1,None))
  samples=[]
  def sample(*args):samples.append(self.bridge.current);return {'same_posted_user_and_terminal_body':True}
  with patch('agent.native_received_screening.live_terminal_sample',side_effect=sample):
   with self.assertRaises(OutcomeUnknown):self.hook.ask(value,lambda:True,deadline=80)
  self.assertEqual(samples,[0.0,1.0,2.0,3.0]);self.assertEqual(self.bridge.clicks,1)
  self.assertEqual(self.bridge.current,3.0);self.reasoner.compose.assert_called_once()
  self.reasoner.request.assert_not_called();self.assertEqual(len(self.bridge.messages),1)

 def test_late_actual_reply_wins_over_previous_terminal_samples(self):
  value=request();value['context']={'requested_count':1};self.harness(value)
  self.bridge.after_click=lambda bridge:bridge.messages.__delitem__(slice(1,None))
  samples=[]
  def sample(*args):
   samples.append(self.bridge.current)
   if len(samples)==3:
    self.bridge.messages.append({'role':'native_assistant_role','text':'COIN: RUNEUSDT',
     'complete':True,'id':'late-actual-reply'})
   return {'same_posted_user_and_terminal_body':True}
  with patch('agent.native_received_screening.live_terminal_sample',side_effect=sample):
   result=self.hook.ask(value,lambda:True,deadline=80)
  self.assertEqual(result['output'],{'symbols':['RUNEUSDT']});self.assertEqual(samples,[0.0,1.0,2.0])
  self.assertEqual(self.bridge.clicks,1);self.reasoner.request.assert_called_once()

 def test_owner_off_stops_terminal_sampling_through_existing_dispatch_gate(self):
  value=request();value['context']={'requested_count':1};self.harness(value)
  self.bridge.after_click=lambda bridge:bridge.messages.__delitem__(slice(1,None))
  allowed=[True];samples=[]
  def sample(*args):samples.append(self.bridge.current);allowed[0]=False;return {'terminal_body':True}
  with patch('agent.native_received_screening.live_terminal_sample',side_effect=sample):
   with self.assertRaises(OutcomeUnknown):self.hook.ask(value,lambda:allowed[0],deadline=80)
  self.assertEqual(samples,[0.0]);self.assertEqual(self.bridge.clicks,1)
  self.reasoner.request.assert_not_called()


class NativeHookTests(unittest.TestCase):
 def distinct_questions_client(self):
  reasoner=client();original=reasoner.request.side_effect
  questions=iter(('Coin mana yang menjadi pilihan akhir?',
   'Apakah coin tersebut pilihan utama atau pembanding?',
   'Apa alasan pilihan utama tetap berlaku sekarang?',
   'Coin mana yang masih didukung momentum?',
   'Apakah likuiditas mendukung pilihan tersebut?',
   'Apakah struktur pasar masih mendukung pilihan utama?',
   'Pilihan mana yang paling jelas saat ini?',
   'Apakah daftar pilihan sudah final?'))
  def respond(request):
   result=original(request)
   if result['decision']['action']=='CLARIFY':result['decision']['question']=next(questions)
   return result
  reasoner.request.side_effect=respond;return reasoner
 def setup_hook(self,bridge=None,reasoner=None,module=None):
  self.bridge=bridge or Bridge();self.reasoner=reasoner or client();self.module=module or native()
  self.enabled=True
  self.gate=Mock(side_effect=lambda:self.enabled)
  self.hook=DelegatedDOMBridge(self.bridge,self.reasoner,native=self.module,
   converter=Mock(),monotonic=self.bridge.clock,wall_clock=time.time)
  return self.hook

 def test_initial_prompt_native_response_id_and_one_final_same_chat_reply_preserved(self):
  hook=self.setup_hook();original=self.bridge._answer
  result=hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(self.bridge.clicks,2);self.assertEqual(self.bridge.fresh_calls,1)
  self.assertEqual(self.bridge.messages[0]['text'],request()['prompt'])
  self.assertTrue(self.bridge.messages[2]['text'].startswith('Coin mana'))
  self.assertEqual(result['assistant_text'],self.bridge.final)
  expected=hashlib.sha256((self.bridge.page.url+'\n'+request()['marker']+'\n'+self.bridge.final).encode()).hexdigest()
  self.assertTrue(result['response_id'].endswith(expected))
  self.assertEqual(set(result),{'output','assistant_text','response_id','chart_evidence'})
  self.assertEqual(self.bridge._answer,original)
  self.assertEqual(self.reasoner.request.call_count,2);self.assertGreaterEqual(self.gate.call_count,4)
  self.assertTrue(all(item[0][0]['gate']=={'robot_on':True,'native_dispatch_verified':True}
                      for item in self.reasoner.request.call_args_list))

 def test_native_complete_setup_does_not_debate_even_if_model_requests_question(self):
  module=native();module.exact_json.return_value={'symbols':['BTCUSDT']}
  hook=self.setup_hook(module=module)
  result=hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(result['assistant_text'],self.bridge.initial)
  self.assertEqual(self.bridge.clicks,1);self.reasoner.request.assert_called_once()

 def test_eight_clarifications_stay_in_one_chat_and_bind_repeated_replies_to_distinct_turns(self):
  bridge=Bridge(initial='BTCUSDT belum lengkap',final='BTCUSDT belum lengkap')
  bridge.after_click=lambda b:b.messages[-1].update(text='FINAL_NATIVE_REPLY BTCUSDT' if b.clicks==9 else b.final)
  hook=self.setup_hook(bridge=bridge,reasoner=self.distinct_questions_client());before=copy.deepcopy(request())
  result=hook.ask(before,self.gate,deadline=80)
  self.assertEqual(result['assistant_text'],'FINAL_NATIVE_REPLY BTCUSDT')
  self.assertEqual(bridge.clicks,9);self.assertEqual(bridge.fresh_calls,1)
  self.assertEqual(bridge.messages[0]['text'],request()['prompt'])
  requests=[call.args[0] for call in self.reasoner.request.call_args_list]
  self.assertEqual(len(requests),9)
  self.assertEqual(len({value['request_id'] for value in requests}),9)
  self.assertEqual({value['conversation_id'] for value in requests},{request()['operation']})
  self.assertEqual(before,request())

 def test_off_after_several_replies_stops_before_another_send(self):
  bridge=Bridge(initial='BTCUSDT incomplete',final='BTCUSDT incomplete')
  def after_click(b):
   if b.clicks==4:self.enabled=False
  bridge.after_click=after_click;hook=self.setup_hook(bridge=bridge,reasoner=self.distinct_questions_client())
  with self.assertRaises(OutcomeUnknown):hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(bridge.clicks,4)

 def test_incomplete_followup_wait_obeys_original_transport_deadline_without_repeating_question(self):
  bridge=Bridge(initial='BTCUSDT incomplete',final='BTCUSDT incomplete')
  bridge.after_click=lambda b:b.messages[-1].update(complete=b.clicks==1)
  hook=self.setup_hook(bridge=bridge)
  with self.assertRaises(OutcomeUnknown):hook.ask(request(),self.gate,deadline=8)
  self.assertEqual(bridge.clicks,2);self.assertEqual(self.reasoner.request.call_count,1)
  self.assertEqual(bridge.current,8)

 def test_malformed_initial_json_can_receive_one_question_without_inventing_output(self):
  module=native();module.exact_json.side_effect=ValueError('malformed initial JSON')
  hook=self.setup_hook(module=module)
  result=hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(result['assistant_text'],self.bridge.final)
  self.assertEqual(self.bridge.clicks,2)

 def test_model_screening_stop_returns_original_reply_and_does_not_supply_prices_or_setup(self):
  hook=self.setup_hook(bridge=Bridge(initial='Pilihan utama saya BTCUSDT karena likuiditas.'),reasoner=client('SCREENING'))
  result=hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(self.bridge.clicks,1)
  self.assertEqual(result['assistant_text'],self.bridge.initial)
  self.assertEqual(result['output'],{'symbols':['BTCUSDT']})

 def test_complete_during_screening_is_refused_before_a_followup_send(self):
  hook=self.setup_hook(reasoner=client('COMPLETE'))
  with self.assertRaises(OutcomeUnknown):hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(self.bridge.clicks,1)
  self.assertEqual(self.reasoner.request.call_count,1)

 def test_robot_off_before_initial_send_makes_no_browser_or_model_request(self):
  hook=self.setup_hook();self.enabled=False
  with self.assertRaises(NotSubmitted):hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(self.bridge.clicks,0);self.reasoner.request.assert_not_called()

 def test_robot_off_after_model_call_prevents_followup_and_keeps_unknown_semantics(self):
  reasoner=client();original=reasoner.request.side_effect
  def run(value):self.enabled=False;return original(value)
  reasoner.request.side_effect=run
  hook=self.setup_hook(reasoner=reasoner)
  with self.assertRaises(OutcomeUnknown):hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(self.bridge.clicks,1)

 def test_foreign_model_authority_or_prices_are_rejected_before_second_browser_send(self):
  for altered in ({'trading_authority':True},
                  {'decision':{'action':'CLARIFY','symbols':[],'question':'Set ENTRY: 999?'}}):
   reasoner=client();original=reasoner.request.side_effect
   def run(value,altered=altered):result=original(value);result.update(altered);return result
   reasoner.request.side_effect=run;hook=self.setup_hook(reasoner=reasoner)
   with self.subTest(altered=altered),self.assertRaises(OutcomeUnknown):
    hook.ask(request(),self.gate,deadline=80)
   self.assertEqual(self.bridge.clicks,1)

 def test_changed_prefix_or_extra_turns_or_followup_attachments_refuse_final_receipt(self):
  def changed(bridge):
   if bridge.clicks==2:bridge.messages[0]['text']='foreign prompt'
  def extra(bridge):
   if bridge.clicks==2:bridge.messages.append({'role':'foreign','text':'unowned'})
  def uploaded(bridge):
   if bridge.clicks==2:bridge.messages[2]['attachments']=['unexpected.png']
  for change in (changed,extra,uploaded):
   bridge=Bridge();bridge.after_click=change;hook=self.setup_hook(bridge=bridge)
   with self.subTest(change=change.__name__),self.assertRaises(OutcomeUnknown):
    hook.ask(request(),self.gate,deadline=80)

 def test_native_budget_is_never_extended_by_model_or_followup(self):
  reasoner=client();original=reasoner.request.side_effect
  def slow(value):self.bridge.current+=100;return original(value)
  reasoner.request.side_effect=slow;hook=self.setup_hook(reasoner=reasoner)
  with self.assertRaises(OutcomeUnknown):hook.ask(request(),self.gate,deadline=10)
  self.assertEqual(self.bridge.clicks,1)

 def test_probe_callback_and_unconfigured_factory_preserve_existing_native_path(self):
  hook=self.setup_hook();callback=Mock()
  result=hook.ask(request(),self.gate,deadline=80,receipt_callback=callback)
  self.reasoner.request.assert_not_called();callback.assert_called_once()
  self.assertEqual(result['assistant_text'],self.bridge.initial)
  with patch.dict(os.environ,{},clear=True):self.assertIs(install_native_bridge(self.bridge),self.bridge)
  with patch.dict(os.environ,{'HARUN_AGENT_DIALOGUE_SOCKET':'/run/agent.sock'},clear=True):
   with self.assertRaises(ValueError):install_native_bridge(self.bridge)

 def test_analysis_review_uses_actual_native_context_converter_without_private_risk_values(self):
  from agent.native_market_context import convert_native_market_context
  from tests.test_agent_native_market_context import native_context
  hook=self.setup_hook(reasoner=client('COMPLETE'))
  self.module.exact_json.return_value={'symbol':'BTCUSDT','side':'HOLD','entry_price':None,
   'stop_loss':None,'take_profit':None,'risk_reward':None}
  hook.converter=convert_native_market_context
  value=request();value['context']=native_context(time.time())
  value['output_schema']={'required':['symbol','side','entry_price','stop_loss','take_profit','risk_reward']}
  result=hook.ask(value,self.gate,deadline=80,chart_images=('native-one','native-two'),
   chart_evidence=({'timeframe':'1h'},{'timeframe':'15m'}))
  actual=self.reasoner.request.call_args.args[0]
  self.assertEqual(actual['phase'],'ANALYSIS')
  self.assertEqual(actual['market_context']['provenance']['chart_kind'],'NATIVE_PUBLIC_KLINES_CONTEXT')
  self.assertNotIn('risk_constraints',json.dumps(actual))
  self.assertNotIn('CONTRACT_SETTINGS_NOT_FOR_MODEL',json.dumps(actual))
  self.assertEqual(result['assistant_text'],self.bridge.initial)
  self.assertEqual(self.bridge.clicks,1)
  self.module.image_artifacts.assert_any_call(('native-one','native-two'),
   ({'timeframe':'1h'},{'timeframe':'15m'}))

 def test_actual_native_turns_ast_attests_original_and_zero_followup_attachments_separately(self):
  source=Path('/tmp/harun-reconciled-production-source/browser_runtime/dom.py')
  if not source.is_file():self.skipTest('Verified private native source absent in ordinary CI')
  cls=next(node for node in ast.parse(source.read_text()).body if isinstance(node,ast.ClassDef) and node.name=='DOMBridge')
  method=copy.deepcopy(next(node for node in cls.body if isinstance(node,ast.FunctionDef) and node.name=='_turns'))
  contract=object()
  class Items:
   def __init__(self,items):self.items=items
   def count(self):return len(self.items)
   def nth(self,index):return self.items[index]
  class Image:
   def __init__(self,name):self.name=name
   def is_visible(self):return True
   def evaluate(self,_):return True
   def get_attribute(self,_):return self.name
  class Footer:
   def __init__(self,complete):self.complete=complete
   def count(self):return 1 if self.complete else 0
   def locator(self,_):return self
  class Body:
   def __init__(self,row):self.row=row
   def count(self):return 1
   def text_content(self):return self.row['text']
   def locator(self,_):return Footer(self.row.get('complete',False))
  class Turn:
   def __init__(self,row,index):self.row,self.index=row,index
   def get_attribute(self,_):return 'message-'+str(self.index)
   def locator(self,selector):
    if selector=='user-body':return Body(self.row) if self.row['user'] else Items([])
    if selector=='assistant-body':return Items([]) if self.row['user'] else Body(self.row)
    return Items([Image(name) for name in self.row.get('attachments',[])])
  namespace={'MESSAGE':'messages','USER_BODY':'user-body','ASSISTANT_BODY':'assistant-body',
   'RAIL_INPUT_GROUP':contract,'COMPLETE_ACTIONS':('copy','like','share')}
  import re
  namespace['re']=re
  exec(compile(ast.fix_missing_locations(ast.Module(body=[method],type_ignores=[])),
   '<verified-native-turns-AST>','exec'),namespace)
  rows=[{'user':True,'text':'original','attachments':['chart-one','chart-two']},
        {'user':False,'text':'initial reply','complete':True},
        {'user':True,'text':'question','attachments':[]},
        {'user':False,'text':'final reply','complete':True}]
  bridge=SimpleNamespace(_dom_contract=contract,uploaded_names=['chart-one','chart-two'],
   _visible=lambda _: [Turn(row,index) for index,row in enumerate(rows)],
   _assistant_text=lambda body:body.row['text'])
  with_original=namespace['_turns'](bridge)
  self.assertEqual(with_original[0]['attachments'],['chart-one','chart-two'])
  self.assertNotEqual(with_original[2]['attachments'],[])
  bridge.uploaded_names=[]
  without=namespace['_turns'](bridge)
  self.assertEqual(without[2]['attachments'],[])
  self.assertNotEqual(without[0]['attachments'],['chart-one','chart-two'])
  self.assertEqual(with_original[3],without[3]);self.assertTrue(without[3]['complete'])
  self.assertEqual(with_original[0]['role'],with_original[2]['role'])
  self.assertEqual(with_original[1]['role'],with_original[3]['role'])

 def test_actual_native_ask_ast_generates_final_id_through_unchanged_receipt_code(self):
  source=Path('/tmp/harun-reconciled-production-source/browser_runtime/dom.py')
  if not source.is_file():self.skipTest('Verified private native source is only present in reconciliation workspace')
  syntax=ast.parse(source.read_text())
  cls=next(node for node in syntax.body if isinstance(node,ast.ClassDef) and node.name=='DOMBridge')
  ask=copy.deepcopy(next(node for node in cls.body if isinstance(node,ast.FunctionDef) and node.name=='ask'))
  class Protocol(ast.NodeTransformer):
   def visit_Constant(self,node):
    if node.value in ('__REDACTED_str_138','__REDACTED_str_139','__REDACTED_str_140'):
     return ast.copy_location(ast.Constant('marker'),node)
    return node
  ask=Protocol().visit(ask)
  module=native()
  namespace={'NotSubmitted':NotSubmitted,'OutcomeUnknown':OutcomeUnknown,'hashlib':hashlib,'time':time,
   'image_artifacts':module.image_artifacts,'request_kind':lambda *_:'SCREENING',
   'user_prompt':lambda payload:payload['prompt'],'exact_json':lambda text,marker:{'native_text':text}}
  exec(compile(ast.fix_missing_locations(ast.Module(body=[ask],type_ignores=[])),'<verified-native-ask-AST>','exec'),namespace)
  class ActualAskBridge(Bridge):pass
  ActualAskBridge.ask=namespace['ask']
  bridge=ActualAskBridge();hook=self.setup_hook(bridge=bridge,module=module)
  result=hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(result['assistant_text'],bridge.final)
  self.assertEqual(result['output'],{'native_text':bridge.final})
  self.assertEqual(bridge.clicks,2);self.assertEqual(bridge.fresh_calls,1)
  self.assertTrue(result['response_id'].endswith(hashlib.sha256((bridge.page.url+'\n'+request()['marker']+'\n'+bridge.final).encode()).hexdigest()))


class NativeFinalStabilityTests(unittest.TestCase):
 setup_hook=NativeHookTests.setup_hook
 def test_native_final_stability_remains_under_unchanged_tight_budget(self):
  bridge=Bridge();native_answer=bridge._answer;reads=[]
  def heavy_native_read(*args,**kwargs):
   bridge.current+=1;reads.append(bridge.current)
   return native_answer(*args,**kwargs)
  bridge._answer=heavy_native_read
  module=native();module.exact_json.return_value={'symbols':['BTCUSDT']}
  reasoner=client('SCREENING');model=reasoner.request.side_effect;at_model=[]
  def observed(value):at_model.append(len(reads));return model(value)
  reasoner.request.side_effect=observed
  hook=self.setup_hook(bridge=bridge,module=module,reasoner=reasoner)
  result=hook.ask(request(),self.gate,deadline=6)
  self.assertEqual(result['assistant_text'],bridge.initial)
  self.assertEqual(at_model,[1])
  self.assertEqual(len(reads),4)  # First answer plus native stable>=3 polls.
  self.assertLess(bridge.current,6)
  self.assertEqual(bridge.clicks,1)

 def test_changed_live_answer_after_mini_is_rejected_before_native_final_receipt(self):
  bridge=Bridge();native_answer=bridge._answer;reads=[]
  def changing(*args,**kwargs):
   reads.append(True)
   if len(reads)==2:bridge.messages[-1]['text']='Changed native setup BTCUSDT'
   return native_answer(*args,**kwargs)
  bridge._answer=changing
  module=native();module.exact_json.return_value={'symbols':['BTCUSDT']}
  hook=self.setup_hook(bridge=bridge,module=module,reasoner=client('SCREENING'))
  with self.assertRaises(OutcomeUnknown):hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(self.reasoner.request.call_count,1)
  self.assertEqual(bridge.clicks,1)

 def test_streaming_footer_never_triggers_mini_or_final_receipt(self):
  bridge=Bridge();bridge.after_click=lambda b:b.messages[-1].update(complete=False)
  hook=self.setup_hook(bridge=bridge,reasoner=client('SCREENING'))
  with self.assertRaises(OutcomeUnknown):hook.ask(request(),self.gate,deadline=2)
  self.reasoner.request.assert_not_called()
  self.assertEqual(bridge.clicks,1)

 def test_off_during_native_final_stability_is_rechecked_after_mini(self):
  bridge=Bridge();native_answer=bridge._answer;reads=[]
  def stop(*args,**kwargs):
   reads.append(True)
   if len(reads)==2:self.enabled=False
   return native_answer(*args,**kwargs)
  bridge._answer=stop
  module=native();module.exact_json.return_value={'symbols':['BTCUSDT']}
  hook=self.setup_hook(bridge=bridge,module=module,reasoner=client('SCREENING'))
  with self.assertRaises(OutcomeUnknown):hook.ask(request(),self.gate,deadline=80)
  self.assertEqual(self.reasoner.request.call_count,1)
  self.assertEqual(bridge.clicks,1)


class NativeActorPatchTests(unittest.TestCase):
 def setUp(self):
  path=Path(__file__).resolve().parents[1]/'scripts/patch_native_browser_hook.py'
  spec=importlib.util.spec_from_file_location('native_actor_patch_test',path)
  self.module=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.module)
  self.raw=b'# keep all original bytes\nclass BrowserActor:\n    def _open_automation(self):\n        from .dom import DOMBridge\n        self._bridge = DOMBridge(page)  # existing comment\n        return self._bridge\n'
 def test_one_expression_changes_and_every_other_byte_is_preserved(self):
  changed,receipt=self.module.patch_native_actor(self.raw,_expected_sha256=hashlib.sha256(self.raw).hexdigest())
  self.assertEqual(changed.replace(self.module.PREFIX,b'').replace(b'DOMBridge(page))',b'DOMBridge(page)'),self.raw)
  self.assertEqual(receipt['changed_expression_count'],1)
  self.assertTrue(receipt['all_other_source_bytes_preserved']);ast.parse(changed)
  self.assertIn(b'# existing comment',changed)
 def test_mismatched_source_missing_or_duplicate_site_never_patches(self):
  with self.assertRaises(self.module.PatchRefused):self.module.patch_native_actor(self.raw)
  for raw in (self.raw.replace(b'DOMBridge(page)',b'Other(page)'),
              self.raw.replace(b'        return',b'        self._bridge = DOMBridge(page)\n        return')):
   with self.assertRaises(self.module.PatchRefused):
    self.module.patch_native_actor(raw,_expected_sha256=hashlib.sha256(raw).hexdigest())
 def test_actual_verified_native_actor_ast_has_exactly_one_compatible_call_site(self):
  path=Path('/tmp/harun-reconciled-production-source/browser_runtime/actor.py')
  if not path.is_file():self.skipTest('Private native AST not present in ordinary CI')
  raw=path.read_bytes()
  result,receipt=self.module.patch_native_actor(raw,_expected_sha256=hashlib.sha256(raw).hexdigest())
  self.assertTrue(receipt['all_other_source_bytes_preserved']);self.assertEqual(result.count(self.module.PREFIX),1)
  self.assertEqual(self.module.NATIVE_ACTOR_SHA256,'0ccb1d63cc898af231e813ed8a3934c219fb9f0dff4f2345bb339c26b729e1ad')


class NativeFreshFollowupTests(unittest.TestCase):
 """New-turn chart facts and durable intent stay inside the native transaction."""
 def harness(self, *, mutate=None, receipt_result=True):
  from agent.native_market_context import convert_native_market_context
  from agent.native_chart_capture import SOURCE
  from agent.native_chart_prompt import install
  from tests.test_agent_closed_candles_200 import NOW, native_context_200
  self.now=NOW+10
  class AttachmentBridge(Bridge):
   def __init__(bridge):
    super().__init__();bridge.pending_names=['initial-15m.png','initial-1h.png']
    bridge.uploaded_names=list(bridge.pending_names);bridge.uploads=[]
    bridge.after_click=lambda b:b.messages[-2].update(attachments=list(b.pending_names))
   def _turns(bridge):
    rows=copy.deepcopy(bridge.messages)
    for row in rows:
     if row['role']=='native_user_role':
      row['attachments']=list(bridge.uploaded_names) if row['attachments']==bridge.uploaded_names else ['unverified']
    return rows
   def _upload(bridge,composer,payload,artifacts):
    bridge.uploads.append((copy.deepcopy(payload),copy.deepcopy(artifacts)))
    bridge.pending_names=[payload['marker']+'-'+row[2]['timeframe']+'-'+row[2]['sha256'][:12]+'.png' for row in artifacts]
    bridge.uploaded_names=list(bridge.pending_names)
    return [{**item[2],'attachment_id':'native:'+hashlib.sha256(name.encode()).hexdigest()}
     for name,item in zip(bridge.pending_names,artifacts)]
  self.bridge=AttachmentBridge();self.module=native()
  self.module.exact_json.side_effect=lambda text,marker:({'symbol':'BTCUSDT','side':'HOLD',
   'entry_price':None,'limit_entry':None,'stop_loss':None,'take_profit':None,'risk_reward':None}
   if text=='FINAL_NATIVE_REPLY BTCUSDT'else None)
  self.value=request();self.value['context']=native_context_200(NOW)
  self.value['output_schema']={'required':['symbol','side','entry_price','stop_loss','take_profit','risk_reward']}
  self.initial=[{'source':SOURCE,'symbol':'BTCUSDT','timeframe':tf,
   'captured_at':datetime.fromtimestamp(NOW,timezone.utc).isoformat(),
   'sha256':hashlib.sha256(('initial-'+tf).encode()).hexdigest(),'bytes':2048} for tf in ('15m','1h')]
  self.fresh={'context':native_context_200(self.now),
   'chart_images':['fresh-15m.png','fresh-1h.png'],
   'chart_evidence':[{'source':SOURCE,'symbol':'BTCUSDT','timeframe':tf,
    'captured_at':datetime.fromtimestamp(self.now,timezone.utc).isoformat(),
    'sha256':hashlib.sha256(('fresh-'+tf).encode()).hexdigest(),'bytes':2048} for tf in ('15m','1h')]}
  if mutate:mutate(self.fresh)
  self.module.image_artifacts.side_effect=lambda paths,evidence:[(path,b'x'*row['bytes'],copy.deepcopy(row)) for path,row in zip(paths,evidence)]
  # Native actor.encode preserves insertion order. The public projection hook
  # must canonicalize its new copy before this unchanged formatter sees it.
  formatter={'user_prompt':lambda value:value['prompt']+'\nCONTEXT_JSON:\n'+json.dumps(value['context'],separators=(',',':'))+'\nMARKER:'+value['marker']}
  # This suite retains the previous image-only formatter ABI to verify that
  # the additive hook still preserves existing transaction/receipt semantics.
  # CSV chooser and four-attachment admission are covered separately.
  previous_formatter=formatter['user_prompt']
  def legacy_prompt(value):
   projected=copy.deepcopy(value)
   projected['context']=json.loads(json.dumps(convert_native_market_context(
    value['context'],now=self.now),sort_keys=True,separators=(',',':')))
   return previous_formatter(projected)
  self.module.user_prompt=legacy_prompt
  self.events=[];self.enabled=True
  self.gate=Mock(side_effect=lambda:self.enabled)
  def refresh(**kwargs):
   self.events.append(('REFRESH',self.bridge.clicks,copy.deepcopy(kwargs['payload'])))
   self.assertLess(self.bridge.current,kwargs['deadline'])
   self.assertIs(kwargs['dispatch_check'](),True)
   return copy.deepcopy(self.fresh)
  def receipt(**kwargs):
   self.events.append((kwargs['stage'],self.bridge.clicks,copy.deepcopy(kwargs['receipt'])))
   self.assertLess(self.bridge.current,kwargs['deadline'])
   return receipt_result
  self.refresh=Mock(side_effect=refresh);self.receipt=Mock(side_effect=receipt)
  self.reasoner=client()
  self.hook=DelegatedDOMBridge(self.bridge,self.reasoner,native=self.module,
   converter=convert_native_market_context,monotonic=self.bridge.clock,wall_clock=lambda:self.now,
   fresh_charts=self.refresh,followup_receipt=self.receipt)
  return self.hook

 def ask(self):
  return self.hook.ask(self.value,self.gate,deadline=80,
   chart_images=('initial-15m','initial-1h'),chart_evidence=self.initial)

 def test_fresh_400_data_and_two_attachments_are_sent_once_with_native_final_identity(self):
  self.harness();before=copy.deepcopy(self.value);result=self.ask()
  self.assertEqual(self.value,before);self.assertEqual(self.bridge.clicks,2)
  self.assertEqual(self.bridge.fresh_calls,1);self.assertEqual(len(self.bridge.uploads),1)
  self.assertEqual(self.reasoner.request.call_count,2);self.refresh.assert_called_once()
  prompt=self.bridge.messages[2]['text'];self.assertTrue(prompt.startswith('Coin mana'))
  start=prompt.index('\nCONTEXT_JSON:\n')+len('\nCONTEXT_JSON:\n')
  context=json.loads(prompt[start:prompt.index('\nMARKER:')])
  self.assertEqual({tf:len(rows) for tf,rows in context['candles'].items()},{'15m':200,'1h':200})
  self.assertEqual(context['observed_at'],self.now)
  self.assertEqual(self.bridge.messages[2]['attachments'],self.bridge.uploaded_names)
  self.assertEqual([e[:2] for e in self.events],[('REFRESH',1),('INTENT',1),('COMPLETE',2)])
  intent=self.events[1][2];complete=self.events[2][2]
  self.assertEqual(intent['closed_candles_total'],400)
  self.assertEqual(intent['original_payload_sha256'],hashlib.sha256(json.dumps(before,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest())
  self.assertEqual(complete['response_id'],result['response_id'])
  self.assertEqual(complete['final_reply_sha256'],hashlib.sha256(self.bridge.final.encode()).hexdigest())
  self.assertEqual(result['chart_evidence'],intent['followup_chart_evidence'])
  self.assertTrue(all('attachment_id' in row for row in result['chart_evidence']))
  self.assertEqual(self.bridge.messages[0]['text'],before['prompt'])
  self.assertEqual(set(result),{'output','assistant_text','response_id','chart_evidence'})

 def test_multiple_analysis_turns_refresh_both_charts_and_chain_all_durable_intents(self):
  self.harness();self.bridge.final='BTCUSDT masih belum lengkap'
  initial_after_click=self.bridge.after_click
  def after_click(b):
   initial_after_click(b)
   if b.clicks==5:b.messages[-1]['text']='FINAL_NATIVE_REPLY BTCUSDT'
  self.bridge.after_click=after_click
  original_refresh=self.refresh.side_effect
  def refresh(**kwargs):
   self.now+=1
   from tests.test_agent_closed_candles_200 import native_context_200
   self.fresh['context']=native_context_200(self.now)
   for row in self.fresh['chart_evidence']:
    row['captured_at']=datetime.fromtimestamp(self.now,timezone.utc).isoformat()
    row['sha256']=hashlib.sha256((row['timeframe']+str(self.now)).encode()).hexdigest()
   return original_refresh(**kwargs)
  self.refresh.side_effect=refresh
  result=self.ask()
  self.assertEqual(self.bridge.clicks,5);self.assertEqual(self.refresh.call_count,4)
  self.assertEqual(len(self.bridge.uploads),4);self.assertEqual(self.bridge.fresh_calls,1)
  intents=[e[2] for e in self.events if e[0]=='INTENT']
  completes=[e[2] for e in self.events if e[0]=='COMPLETE']
  self.assertEqual([r['followup_sequence'] for r in intents],[1,2,3,4])
  for index,intent in enumerate(intents):
   previous=None if index==0 else hashlib.sha256(json.dumps(intents[index-1],
    sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()
   self.assertEqual(intent['previous_followup_intent_sha256'],previous)
   self.assertEqual(intent['closed_candles_total'],400)
   self.assertEqual(completes[index]['response_id'],result['response_id'])
  self.assertEqual(result['chart_evidence'],intents[-1]['followup_chart_evidence'])
  self.assertEqual(len({tuple(r['followup_attachment_names']) for r in intents}),4)

 def test_incomplete_followup_turn_waits_for_thumbnail_and_stream_completion(self):
  self.harness();original_click=self.bridge.after_click
  pending={}
  def clicked(b):
   original_click(b)
   if b.clicks==2:
    pending['answer']=b.messages.pop()
    pending['names']=list(b.messages[-1]['attachments'])
    b.messages[-1]['attachments']=[]
    pending['waits']=0
  self.bridge.after_click=clicked
  original_wait=self.bridge.page.wait_for_timeout
  def wait(milliseconds):
   original_wait(milliseconds)
   if pending:
    pending['waits']+=1
    if pending['waits']==2:
     self.bridge.messages[-1]['attachments']=pending['names']
     self.bridge.messages.append({**pending['answer'],'text':'streaming','complete':False})
    elif pending['waits']==4:
     self.bridge.messages[-1]=pending['answer']
  self.bridge.page.wait_for_timeout=wait
  result=self.ask()
  self.assertEqual(result['assistant_text'],'FINAL_NATIVE_REPLY BTCUSDT')
  self.assertGreaterEqual(pending['waits'],4);self.assertEqual(self.bridge.clicks,2)
  self.assertEqual([e[0] for e in self.events],['REFRESH','INTENT','COMPLETE'])

 def test_missing_callbacks_refuse_analysis_before_second_fill_or_send(self):
  for missing in ('fresh_charts','followup_receipt'):
   self.harness();setattr(self.hook,missing,None)
   with self.subTest(missing=missing),self.assertRaises(OutcomeUnknown):self.ask()
   self.assertEqual(self.bridge.clicks,1);self.assertEqual(self.bridge.uploads,[])
   self.assertEqual(self.bridge.composer.input_value(),'')

 def test_failed_chart_capture_records_bound_reply_without_followup_intent_or_send(self):
  from agent.native_chart_followup import FollowupUnavailable
  from agent.native_turn_batch import retain_return_failure
  self.harness()
  self.refresh.side_effect=FollowupUnavailable('NATIVE_200_FOLLOWUP_UNVERIFIED')
  with tempfile.TemporaryDirectory() as root:
   def save(_root,payload,state,clock,deadline,error):
    retain_return_failure(root,payload,state,clock,deadline,error)
   with patch('agent.native_turn_batch.retain_return_failure',side_effect=save):
    with self.assertRaises(OutcomeUnknown):self.ask()
   path,=Path(root).glob('native-return-failure-*.json')
   record=json.loads(path.read_text())
  self.assertEqual(self.bridge.clicks,1)
  self.assertEqual(self.bridge.uploads,[])
  self.receipt.assert_not_called()
  self.assertEqual(record['followup_intent_sha256'],[])
  self.assertEqual(record['followup_capture_failure']['stage'],'CHART_CAPTURE_BEFORE_FOLLOWUP_INTENT')
  self.assertEqual(record['followup_capture_failure']['assistant_sha256'],
   hashlib.sha256(self.bridge.messages[-1]['text'].encode()).hexdigest())
  self.assertEqual(record['followup_capture_failure']['turn_count'],1)
  self.assertIs(record['followup_capture_failure']['authorizes_replay'],False)
  self.assertEqual(len(record['followup_capture_failure']['transcript_sha256']),64)
  self.assertNotIn(self.bridge.messages[-1]['text'],json.dumps(record))

 def test_false_or_failed_durable_intent_never_sends_followup(self):
  for failure in (False,OSError('private path must not escape')):
   self.harness(receipt_result=False)
   if isinstance(failure,Exception):self.receipt.side_effect=failure
   with self.subTest(failure=type(failure).__name__),self.assertRaises(OutcomeUnknown):self.ask()
   self.assertEqual(self.bridge.clicks,1)
   self.assertEqual(self.bridge.composer.input_value(),'')

 def test_complete_receipt_failure_is_unknown_and_never_replays(self):
  self.harness();original=self.receipt.side_effect
  def fail(**kwargs):
   result=original(**kwargs)
   return result if kwargs['stage']=='INTENT' else False
  self.receipt.side_effect=fail
  with self.assertRaises(OutcomeUnknown):self.ask()
  self.assertEqual(self.bridge.clicks,2);self.refresh.assert_called_once()
  self.assertEqual([e[0] for e in self.events],['REFRESH','INTENT','COMPLETE'])

 def test_reused_initial_context_foreign_symbol_missing_candles_or_old_png_refused(self):
  from tests.test_agent_closed_candles_200 import NOW,native_context_200
  changes=[lambda f:f.update(context=native_context_200(NOW)),
   lambda f:f['context'].update(symbol='ETHUSDT'),
   lambda f:f['context']['timeframes']['15m'].update(candles=f['context']['timeframes']['15m']['candles'][-200:]),
   lambda f:f['chart_evidence'][0].update(captured_at=datetime.fromtimestamp(NOW,timezone.utc).isoformat()),
   lambda f:f['chart_evidence'][0].update(source='BINANCE_USDM_FUTURES_WEB'),
   lambda f:f['chart_evidence'][0].update(symbol='ETHUSDT'),
   lambda f:f['chart_evidence'][1].update(timeframe='15m'),
   lambda f:f.update(unreviewed='field')]
  for change in changes:
   self.harness(mutate=change)
   with self.subTest(change=changes.index(change)),self.assertRaises(OutcomeUnknown):self.ask()
   self.assertEqual(self.bridge.clicks,1);self.receipt.assert_not_called()

 def test_truncated_context_prompt_or_broken_native_upload_receipt_refused(self):
  for change in ('truncated','receipt','names'):
   self.harness()
   if change=='truncated':self.module.user_prompt=lambda payload:payload['prompt']+'\nshort context'
   else:
    original=self.bridge._upload
    def bad(*args,**kwargs):
     rows=original(*args,**kwargs)
     if change=='receipt':rows[0]['sha256']='a'*64
     else:self.bridge.uploaded_names=['only-one.png']
     return rows
    self.bridge._upload=bad
   with self.subTest(change=change),self.assertRaises(OutcomeUnknown):self.ask()
   self.assertEqual(self.bridge.clicks,1);self.receipt.assert_not_called()

 def test_off_or_deadline_after_refresh_or_intent_prevents_second_click(self):
  for point in ('refresh','intent','deadline','navigation'):
   self.harness()
   if point=='refresh':
    original=self.refresh.side_effect
    def refresh(**kwargs):result=original(**kwargs);self.enabled=False;return result
    self.refresh.side_effect=refresh
   else:
    original=self.receipt.side_effect
    def receipt(**kwargs):
     result=original(**kwargs)
     if point=='intent':self.enabled=False
     elif point=='navigation':self.bridge.page.url='https://fixture.invalid/chat/foreign'
     else:self.bridge.current=100
     return result
    self.receipt.side_effect=receipt
   with self.subTest(point=point),self.assertRaises(OutcomeUnknown):self.ask()
   self.assertEqual(self.bridge.clicks,1)

 def test_foreign_final_attachments_or_changed_initial_prefix_never_complete(self):
  for point in ('attachments','prefix'):
   self.harness();original=self.bridge.after_click
   def changed(bridge):
    original(bridge)
    if bridge.clicks==2:
     if point=='attachments':bridge.messages[2]['attachments']=['foreign.png']
     else:bridge.messages[0]['text']='mutated initial request'
   self.bridge.after_click=changed
   with self.subTest(point=point),self.assertRaises(OutcomeUnknown):self.ask()
   self.assertEqual(self.bridge.clicks,2)
   self.assertEqual([e[0] for e in self.events],['REFRESH','INTENT'])

 def test_off_after_formatter_or_composer_discovery_prevents_upload_or_fill(self):
  for point in ('formatter','upload_composer','fill_composer'):
   self.harness()
   if point=='formatter':
    original=self.module.user_prompt
    def render(payload):
     result=original(payload)
     if self.bridge.clicks:self.enabled=False
     return result
    self.module.user_prompt=render
   else:
    original=self.bridge._visible;calls=[]
    def visible(selector):
     result=original(selector)
     if selector==self.bridge._dom_contract.composer:
      calls.append(selector)
      if len(calls)==(1 if point=='upload_composer' else 2):self.enabled=False
     return result
    self.bridge._visible=visible
   with self.subTest(point=point),self.assertRaises(OutcomeUnknown):self.ask()
   self.assertEqual(self.bridge.clicks,1);self.assertEqual(self.bridge.composer.input_value(),'')
   self.assertEqual(len(self.bridge.uploads),1 if point=='fill_composer' else 0)

 def test_callback_cannot_mutate_original_request(self):
  self.harness();original=self.refresh.side_effect
  def refresh(**kwargs):
   result=original(**kwargs);kwargs['payload']['prompt']='mutated private copy'
   return result
  self.refresh.side_effect=refresh;before=copy.deepcopy(self.value);result=self.ask()
  self.assertEqual(self.value,before);self.assertEqual(self.bridge.clicks,2)
  self.assertEqual(result['assistant_text'],self.bridge.final)
  self.assertEqual(self.reasoner.request.call_count,2);self.refresh.assert_called_once()

 def test_factory_requires_configured_dialogue_and_preserves_explicit_callback_identity(self):
  self.harness()
  with patch.dict(os.environ,{},clear=True):
   with self.assertRaises(ValueError):install_native_bridge(self.bridge,fresh_charts=self.refresh)
   with self.assertRaises(ValueError):install_native_bridge(self.bridge,followup_receipt='unreviewed')
  configured={'HARUN_AGENT_DIALOGUE_SOCKET':'/run/agent.sock',
   'HARUN_AGENT_DIALOGUE_TOKEN_FILE':'/private/token'}
  with patch.dict(os.environ,configured,clear=True),patch('agent.dialogue_client.DialogueClient',return_value=self.reasoner),patch('agent.native_browser_hook.importlib.import_module',return_value=self.module):
   installed=install_native_bridge(self.bridge,fresh_charts=self.refresh,followup_receipt=self.receipt)
   self.assertIs(installed.fresh_charts,self.refresh);self.assertIs(installed.followup_receipt,self.receipt)
   self.assertIs(install_native_bridge(installed,fresh_charts=self.refresh,followup_receipt=self.receipt),installed)
   with self.assertRaises(ValueError):install_native_bridge(installed,fresh_charts=lambda **kwargs:None)


if __name__=='__main__':unittest.main()
