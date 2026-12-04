"""Mini interprets original screening prose; fixtures never call a provider."""
import copy
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from agent.neurobro_reply import (ReplyIncomplete,parse_screening_reply,
    screening_interpretation,screening_market_hold)
from tests import test_native_browser_hook as fixtures
from worker.account_state import screening_contract

FINAL_DISPLAY=('Ini 2 pilihan final - tanpa koin pembanding:\n\n'
 'COIN: FILUSDT Perpetual - LONG, momentum terkuat + short-squeeze $1.2M. '
 'Entry 0.765 | SL 0.738 | TP 0.80/0.83.\n\n'
 'COIN: ATOMUSDT Perpetual - LONG, gain 24 jam tertinggi + OI tumbuh. '
 'Entry 1.33 | SL 1.27 | TP 1.42/1.47.\n\nJSON sesuai format lo:\n'
 '```json\n[{"COIN":"FILUSDT Perpetual","ARAH":"LONG","ENTRY":0.765,"TP":0.80,"SL":0.738},'
 '{"COIN":"ATOMUSDT Perpetual","ARAH":"LONG","ENTRY":1.33,"TP":1.42,"SL":1.27}]\n```')

def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()

def receipt(request,symbols,*,action='SCREENING',question=''):
 return {'schema_version':1,'ok':True,**{key:request[key]for key in('request_id','conversation_id','phase','reply_sha256')},
  'authority':'DIALOGUE_CONTROL_ONLY','trading_authority':False,'decision':{'action':action,'symbols':symbols,'question':question},
  'needs_followup':action=='CLARIFY','reason':'DIALOGUE_DECISION'}

def bound(reply,symbols,*,count=2):
 payload=fixtures.request();_,payload['output_schema']=screening_contract(count)
 payload['context']={'requested_count':count,'excluded_symbols':[]}
 turns=[{'role':'user','text':'Pilih coin sesuai kapasitas.','attachments':[]},
        {'role':'assistant','text':reply,'complete':True,'id':'original-native-id'}]
 sha=hashlib.sha256(reply.encode()).hexdigest()
 identity=digest({'operation':payload['operation'],'request_sha256':payload['request_sha256'],
  'reply_sha256':sha,'phase':'SCREENING','transcript_sha256':digest(turns)})
 request={'schema_version':1,'request_id':identity,'conversation_id':'neurobro:original-room','phase':'SCREENING',
  'reply':reply,'reply_sha256':sha,'market_context':None,'gate':{'robot_on':True,'native_dispatch_verified':True},'deadline_epoch':1}
 return payload,request,receipt(request,symbols),turns

class SemanticScreeningTests(unittest.TestCase):
 def test_bound_screening_keeps_coin_identity_separate_from_conditional_directions(self):
  coins=['AVAXUSDT','SOLUSDT']  # Mini's order need not match the final JSON order.
  first='Pilih $SOLUSDT untuk long bersyarat dan $AVAXUSDT untuk short bersyarat - tunggu konfirmasi.'
  middle='$AVAXUSDT - Short hanya jika volume meningkat.'
  last='COIN dipilih: $SOLUSDT - momentum; $AVAXUSDT - likuid, short bersyarat.'
  tail='{"SYMBOLS":["SOLUSDT","AVAXUSDT"]}'
  def reply(first_line=first,middle_line=middle,last_line=last):
   return '\n'.join((first_line,middle_line,last_line,tail))
  r=reply()
  self.assertEqual(screening_interpretation(r,*bound(r,coins)),{'symbols':coins})
  with self.assertRaisesRegex(ReplyIncomplete,'SCREENING_AMBIGUOUS'):
   parse_screening_reply(r)
  for r in (reply(first+' Pilih hanya jika volume naik.'),
   reply(first_line=first.replace(' dan ', ' atau ')),
   reply(first_line=first.replace('$SOLUSDT', '$LINKUSDT')),
   reply(middle_line='Pilihan alternatif: $ETHUSDT.'),
   reply(middle_line='LONG jika breakout.'),
   reply(middle_line='CSV tidak terbaca.'),
   reply(last_line=last.replace('short bersyarat','long bersyarat')),
   reply(last_line=last.replace('momentum','momentum jika volume naik')),
   reply(last_line=last.replace('$SOLUSDT','$LINKUSDT')),
   reply(last_line=last.replace('$AVAXUSDT','$SOLUSDT'))):
   with self.subTest(reply=r),self.assertRaises(ReplyIncomplete):
    screening_interpretation(r,*bound(r,coins))
  r=reply()
  args=bound(r,coins)
  args[0]['context']['excluded_symbols']=['AVAXUSDT']
  with self.assertRaisesRegex(ReplyIncomplete,'EXCLUDED_SYMBOL'):
   screening_interpretation(r,*args)

 def test_entry_caution_preserves_an_agreed_shortlist_without_weakening_material_checks(self):
  from agent.neurobro_reply import parse_analysis_reply
  sentence = ('Data yang ada belum cukup untuk menyebut salah satunya punya peluang profit tinggi '
   'atau memberi arah entry.')
  reply = ('Pilih $DOGEUSDT dan $XRPUSDT sebagai kandidat pantauan.\n' + sentence + '\n'
   'Coin dipilih: $DOGEUSDT - relatif lebih tahan; $XRPUSDT - likuiditas futures tinggi.\n'
   '{"SYMBOLS":["DOGE_USDT","XRP_USDT"]}')
  symbols = ['DOGEUSDT', 'XRPUSDT']
  self.assertEqual(screening_interpretation(reply,*bound(reply,symbols)),{'symbols':symbols})
  with self.assertRaisesRegex(ReplyIncomplete,'JSON_SUMMARY_INVALID'):
   parse_screening_reply(reply)
  for material in ('Chart 15M belum terbaca.', 'CSV yang diberikan tidak lengkap.', 'Data belum cukup.'):
   unreadable = reply.replace(sentence,sentence+' '+material)
   with self.subTest(material=material),self.assertRaisesRegex(ReplyIncomplete,'INPUT_UNREADABLE'):
    screening_interpretation(unreadable,*bound(unreadable,symbols))
  with self.assertRaisesRegex(ReplyIncomplete,'INPUT_UNREADABLE'):
   parse_analysis_reply(sentence+'\n{"COIN":"DOGEUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}',
    'DOGEUSDT')

 def test_actual_nov14_bare_json_uses_original_mini_reading_without_screening_prices(self):
  row=json.loads((Path(__file__).parent/'fixtures/neurobro_screening_alias_20261114.json').read_text())
  reply=row['reply'];symbols=row['mini_decision']['symbols'];args=bound(reply,symbols);before=copy.deepcopy(args)
  self.assertEqual(hashlib.sha256(reply.encode()).hexdigest(),row['reply_sha256'])
  self.assertEqual(row['mini_decision'],{'action':'SCREENING','symbols':['OPUSDT','ENAUSDT'],'question':''})
  with self.assertRaisesRegex(ReplyIncomplete,'JSON_SUMMARY_INVALID'):parse_screening_reply(reply)
  self.assertEqual(screening_interpretation(reply,*args),{'symbols':symbols})
  self.assertEqual(args,before)
  # Unsolicited screening prices, sides and R:R are never an ANALYSIS setup.
  from agent.neurobro_reply import parse_analysis_reply
  with self.assertRaises(ReplyIncomplete):parse_analysis_reply(reply,'OPUSDT')

 def test_semantic_alias_summary_is_generic_and_keeps_original_source_and_phase(self):
  for summary in ('{"SYMBOLS":["LINK","FET"]}',
   '```json\n{"SYMBOLS":["link","FETUSDT"]}\n```'):
   reply='Pilihan final saya $LINK dan $FET; $BTC hanya pembanding.\n\n'+summary
   args=bound(reply,['LINKUSDT','FETUSDT']);before=copy.deepcopy(args)
   self.assertEqual(screening_interpretation(reply,*args),{'symbols':['LINKUSDT','FETUSDT']})
   self.assertEqual(args,before)
   with self.assertRaises(ReplyIncomplete):parse_screening_reply(reply)

 def test_alias_summary_keeps_attribution_uniqueness_capacity_and_exclusion_guards(self):
  for reply in ('{"SYMBOLS":["OP","ENA"]}',
   '$OPBTC dan $ENA merupakan pembanding.\n{"SYMBOLS":["OP","ENA"]}',
   '$OP dan $ENA adalah pilihan.\n{"SYMBOLS":["OP","OTHER"]}',
   '$OP dan $ENA adalah pilihan.\n{"SYMBOLS":["OP","OPUSDT"]}',
   '$OP dan $ENA adalah pilihan.\n{"SYMBOLS":["OP"]}',
   '$OP dan $ENA adalah pilihan.\n{"SYMBOLS":["OP","ENA"],"ENTRY":"1"}'):
   with self.subTest(reply=reply),self.assertRaises(ReplyIncomplete):
    screening_interpretation(reply,*bound(reply,['OPUSDT','ENAUSDT']))
  reply='$OP dan $ENA adalah pilihan.\n{"SYMBOLS":["OP","ENA"]}'
  args=bound(reply,['OPUSDT','ENAUSDT']);args[0]['context']['excluded_symbols']=['ENAUSDT']
  with self.assertRaisesRegex(ReplyIncomplete,'EXCLUDED_SYMBOL'):screening_interpretation(reply,*args)
  args=bound(reply,['OPUSDT','ENAUSDT']);args[0]['context']['requested_count']=1
  with self.assertRaisesRegex(ReplyIncomplete,'COUNT_MISMATCH'):screening_interpretation(reply,*args)

 def test_alias_json_cannot_hide_conflicting_explicit_finals_or_prior_json(self):
  for prefix in ('Keputusan final\nCOIN: BTCUSDT, ETHUSDT',
   'Keputusan final\nCOIN: $BTC, $ETH',
   'Keputusan final\nCOIN: $BTC, $ETH.',
   'Keputusan final: $BTC dan $ETH',
   'Keputusan final: BTCUSDT dan ETHUSDT.',
   'Pilihan final saya $BTC dan $ETH',
   'Pilihan final saya $BTC dan $ETH.',
   'Ringkasan Picks:\n$BTC\n$ETH',
   'COIN YANG DIPILIH:\n$BTC\n$ETH',
   'Keputusan final\nCOIN: $BTC, $ETH\n\nRingkasan Picks:\n$OP\n$ENA',
   'Keputusan final\nCOIN: $BTC, $ETH\n\nCOIN YANG DIPILIH:\n$OP\n$ENA',
   '{"SYMBOLS":["BTCUSDT","ETHUSDT"]}',
   '{"SYMBOLS":["BTC","ETH"]}'):
   reply='OPUSDT dan ENAUSDT hanya pembanding.\n\n'+prefix+'\n\n{"SYMBOLS":["OP","ENA"]}'
   with self.subTest(prefix=prefix),self.assertRaises(ReplyIncomplete):
    screening_interpretation(reply,*bound(reply,['OPUSDT','ENAUSDT']))
  # Reasons/comparisons do not become final choices, even with cashtags.
  reply=('Keputusan final\nCOIN: $OP, $ENA\n\nAlasan: lebih layak dibanding $BTC dan $ETH.'
   '\n\n{"SYMBOLS":["OP","ENA"]}')
  self.assertEqual(screening_interpretation(reply,*bound(reply,['OPUSDT','ENAUSDT'])),
   {'symbols':['OPUSDT','ENAUSDT']})
  for prefix in ('Keputusan final\nCOIN: $OPUSDT, $ENAUSDT',
   'Keputusan final\nCOIN: $OP\nCOIN: $ENA',
   'Keputusan final\nCOIN: OPUSDT\nCOIN: ENAUSDT',
   'Keputusan final\nCOIN: $OP, $ENA.\n\nTabel pembanding:\nCOIN: $BTC, $ETH',
   'Ringkasan Picks:\n$OP\n$ENA'):
   reply=prefix+'\n\n{"SYMBOLS":["OP","ENA"]}'
   with self.subTest(valid_prefix=prefix):
    self.assertEqual(screening_interpretation(reply,*bound(reply,['OPUSDT','ENAUSDT'])),
     {'symbols':['OPUSDT','ENAUSDT']})
  for prefix in ('$OP dan $ENA. Pilihan jika breakout:',
   '$OP dan $ENA. Data chart belum terbaca.'):
   reply=prefix+'\n{"SYMBOLS":["OP","ENA"]}'
   with self.subTest(prefix=prefix),self.assertRaises(ReplyIncomplete):
    screening_interpretation(reply,*bound(reply,['OPUSDT','ENAUSDT']))

 def test_actual_nov10_replies_use_mini_semantics_without_asking_the_same_format_again(self):
  fixture=json.loads((Path(__file__).parent/'fixtures/neurobro_screening_semantic_20261110.json').read_text())
  self.assertEqual(len(fixture['replies']),6)
  for row in fixture['replies']:
   with self.subTest(sha256=row['sha256']):
    self.assertEqual(hashlib.sha256(row['reply'].encode()).hexdigest(),row['sha256'])
    self.assertEqual(len(row['reply']),row['characters'])
    symbols=row['mini_decision']['symbols']
    self.assertEqual(screening_interpretation(row['reply'],*bound(row['reply'],symbols)),{'symbols':symbols})
    if row['before_parse']['capacity']['error']:
     with self.assertRaisesRegex(ReplyIncomplete,row['before_parse']['capacity']['error']):parse_screening_reply(row['reply'])

 def test_screening_alternative_adjective_stays_with_the_agreed_coin_description(self):
  symbols=['SOLUSDT','AVAXUSDT']
  final='\n{"SYMBOLS":["SOLUSDT","AVAXUSDT"]}'
  for detail in ('AVAXUSDT - narasi alternatif, cukup likuid, momentum membaik',
   '$AVAX — momentum alternatif, volume tinggi, spread tipis.'):
   reply='SOLUSDT dan AVAXUSDT adalah pilihan saya.\n'+detail+final
   with self.subTest(detail=detail):
    self.assertEqual(screening_interpretation(reply,*bound(reply,symbols)),{'symbols':symbols})
    with self.assertRaisesRegex(ReplyIncomplete,'NEUROBRO_SCREENING_AMBIGUOUS'):
     parse_screening_reply(reply)
  for detail in ('Pilihan alternatif: SOLUSDT dan AVAXUSDT',
   'AVAXUSDT - pilihan alternatif, cukup likuid, momentum membaik',
   'AVAXUSDT - momentum alternatif, volume tinggi, jika breakout',
   'AVAXUSDT - momentum alternatif, volume tinggi, kalau setup gagal',
   'AVAXUSDT - momentum alternatif, BTC atau ETH, spread tipis',
   'AVAXUSDT - momentum alternatif, BTC dan ETH, spread tipis',
   'AVAXUSDT - momentum alternatif, volume tinggi, atau ganti ETHUSDT',
   'DOTUSDT - momentum alternatif, volume tinggi, spread tipis',
   'AVAXUSDT - momentum alternatif, volume tinggi. Pilih BTCUSDT, spread tipis',
   'AVAXUSDT - momentum alternatif, volume tinggi, spread tipis. Pilihan alternatif: SOLUSDT'):
   reply='SOLUSDT dan AVAXUSDT adalah pilihan saya.\n'+detail+final
   with self.subTest(detail=detail),self.assertRaises(ReplyIncomplete):
    screening_interpretation(reply,*bound(reply,symbols))
  detail='AVAXUSDT - momentum alternatif, volume tinggi, spread tipis'
  for prior in ('LONG jika reclaim berhasil.', 'Pilihan alternatif: SOLUSDT atau ETHUSDT.',
   'Alternatif: SOLUSDT, BTCUSDT.'):
   reply=prior+'\nSOLUSDT dan AVAXUSDT.\n'+detail+final
   with self.subTest(prior=prior),self.assertRaisesRegex(ReplyIncomplete,'NEUROBRO_SCREENING_AMBIGUOUS'):
    screening_interpretation(reply,*bound(reply,symbols))

 def test_quantified_screening_description_preserves_the_agreed_choices(self):
  symbols=['SOLUSDT','AVAXUSDT']
  final='\n{"SYMBOLS":["SOLUSDT","AVAXUSDT"]}'
  for detail in ('AVAXUSDT - narasi alternatif, kenaikan +12.4%, OI $23.8M',
   'AVAXUSDT - momentum alternatif, likuiditas ~1.5x, RSI 61.7',
   'AVAXUSDT - TA kontras di momentum alternatif, R:R masih ~2.1, acuan RR2 valid',
   'AVAXUSDT - TA kontras di momentum alternatif, R/R masih ~2.1, acuan TP2 valid',
   'AVAXUSDT - TA kontras di momentum alternatif, RR masih ~2.1, acuan TF4 valid'):
   reply='SOLUSDT dan AVAXUSDT adalah pilihan saya.\n'+detail+final
   with self.subTest(detail=detail):
    self.assertEqual(screening_interpretation(reply,*bound(reply,symbols)),{'symbols':symbols})
    with self.assertRaisesRegex(ReplyIncomplete,'NEUROBRO_SCREENING_AMBIGUOUS'):
     parse_screening_reply(reply)
  for detail in ('AVAXUSDT - pilihan alternatif, naik 4%, OI 21M',
   'AVAXUSDT - narasi alternatif, jika naik 4%, OI 21M',
   'AVAXUSDT - narasi alternatif, naik 4%, ganti ke DOTUSDT',
   'AVAXUSDT - narasi alternatif, naik 4%, bandingkan DOTUSDT 21M',
   'AVAXUSDT - narasi alternatif, naik 4%, BTC 21M',
   'AVAXUSDT - narasi alternatif, naik 4%, 1000PEPE',
   'AVAXUSDT - narasi alternatif, naik 4%, OI tinggi',
   'AVAXUSDT - TA kontras di momentum alternatif, R:R masih tinggi, acuan RR2 valid',
   'AVAXUSDT - TA kontras di momentum alternatif, X:X masih ~2.1, acuan RR2 valid',
   'AVAXUSDT - TA kontras di momentum alternatif, R:R masih ~2.1, acuan ABC2 valid',
   'AVAXUSDT - TA kontras di momentum alternatif, R:R masih ~2.1, acuan RR200 valid',
   'AVAXUSDT - TA kontras di momentum alternatif, R:R masih ~2.1, acuan TAUSDT valid',
   'AVAXUSDT - TA merupakan pilihan alternatif, R:R masih ~2.1, acuan RR2 valid',
   'AVAXUSDT - TA kontras di momentum alternatif, R:R masih ~2.1, jika RR2 valid'):
   reply='SOLUSDT dan AVAXUSDT adalah pilihan saya.\n'+detail+final
   with self.subTest(detail=detail),self.assertRaises(ReplyIncomplete):
    screening_interpretation(reply,*bound(reply,symbols))

 def test_original_fil_ltc_choice_and_rotation_exclusion_are_different_questions_not_format_errors(self):
  rows=json.loads((Path(__file__).parent/'fixtures/neurobro_screening_semantic_20261110.json').read_text())['replies']
  first=next(r['reply']for r in rows if r['characters']==1413)
  updated=next(r['reply']for r in rows if r['characters']==831)
  args=bound(first,['FILUSDT','LTCUSDT'])
  self.assertEqual(screening_interpretation(first,*args),{'symbols':['FILUSDT','LTCUSDT']})
  args[0]['context']['excluded_symbols']=['LTCUSDT']
  with self.assertRaisesRegex(ReplyIncomplete,'EXCLUDED_SYMBOL'):screening_interpretation(first,*args)
  args=bound(updated,['FILUSDT','ATOMUSDT']);args[0]['context']['excluded_symbols']=['LTCUSDT']
  self.assertIn('LTCUSDT',updated)
  self.assertEqual(screening_interpretation(updated,*args),{'symbols':['FILUSDT','ATOMUSDT']})

 def test_paragraph_table_json_and_final_excerpt_keep_actual_mini_choices_without_prices(self):
  for reply in (FINAL_DISPLAY,
   'BTCUSDT hanya pembanding likuiditas. Untuk kondisi sekarang saya memilih FILUSDT dan ATOMUSDT sebagai dua kandidat final.',
   '| Pilihan akhir | Alasan |\n| FILUSDT | Momentum |\n| ATOMUSDT | Struktur |',
   '[{"COIN":"FILUSDT","ARAH":"LONG","ENTRY":0.765,"TP":0.8,"SL":0.738},{"COIN":"ATOMUSDT","ARAH":"LONG","ENTRY":1.33,"TP":1.42,"SL":1.27}]'):
   with self.subTest(reply=reply):
    args=bound(reply,['FILUSDT','ATOMUSDT']);before=copy.deepcopy(args)
    self.assertEqual(screening_interpretation(reply,*args),{'symbols':['FILUSDT','ATOMUSDT']})
    self.assertEqual(args,before)
  reply='Untuk satu slot, pilihan final saya $LINK; BTCUSDT hanya pembanding.'
  self.assertEqual(screening_interpretation(reply,*bound(reply,['LINKUSDT'],count=1)),{'symbols':['LINKUSDT']})
  reply='Tabel pembanding:\nCOIN: BTCUSDT, ETHUSDT\n\nPilihan final saya FILUSDT dan ATOMUSDT.'
  self.assertEqual(parse_screening_reply(reply),{'symbols':['BTCUSDT','ETHUSDT']})
  self.assertEqual(screening_interpretation(reply,*bound(reply,['FILUSDT','ATOMUSDT'])),{'symbols':['FILUSDT','ATOMUSDT']})

 def test_wrong_source_transcript_receipt_capacity_exclusion_or_foreign_symbol_refuses(self):
  reply='Saya memilih FILUSDT dan ATOMUSDT, bukan BTCUSDT sebagai pembanding.'
  for failure in('operation','wire','reply','message_id','result_id','authority','gate','count','exclusion','foreign','duplicate'):
   with self.subTest(failure=failure):
    payload,request,result,turns=bound(reply,['FILUSDT','ATOMUSDT'])
    if failure=='operation':payload['operation']+='x'
    elif failure=='wire':payload['request_sha256']='e'*64
    elif failure=='reply':request['reply']+=' changed'
    elif failure=='message_id':turns[-1]['id']='different-live-author'
    elif failure=='result_id':result['request_id']='e'*64
    elif failure=='authority':result['trading_authority']=True
    elif failure=='gate':request['gate']['robot_on']=False
    elif failure=='count':payload['context']['requested_count']=1
    elif failure=='exclusion':payload['context']['excluded_symbols']=['FILUSDT']
    elif failure=='foreign':result['decision']['symbols']=['ETHUSDT','ATOMUSDT']
    elif failure=='duplicate':result['decision']['symbols']=['FILUSDT','FILUSDT']
    with self.assertRaises(ReplyIncomplete):screening_interpretation(reply,payload,request,result,turns)

 def test_actual_strong_final_choice_cannot_be_replaced_with_comparison_or_conditional_choice(self):
  reply='BTCUSDT hanya pembanding.\n\nKeputusan final\nCOIN: FILUSDT, ATOMUSDT'
  self.assertEqual(parse_screening_reply(reply),{'symbols':['FILUSDT','ATOMUSDT']})
  with self.assertRaisesRegex(ReplyIncomplete,'DECISION_CONFLICT'):
   screening_interpretation(reply,*bound(reply,['BTCUSDT','ATOMUSDT']))
  for action,question in(('CLARIFY','Pilihan mana yang final jika syarat belum terjadi?'),('HOLD','')):
   payload,request,result,turns=bound('FILUSDT atau ATOMUSDT jika breakout; belum ada pilihan final.',[])
   result=receipt(request,[],action=action,question=question)
   with self.assertRaises(ReplyIncomplete):screening_interpretation(request['reply'],payload,request,result,turns)
  original='COIN PILIHAN:\nARBUSDT Perpetual - HOLD, pasar belum layak.\nZECUSDT Perpetual - HOLD, momentum lemah.'
  self.assertTrue(screening_market_hold(original,['ARBUSDT','ZECUSDT']))
  reply='COIN: SUIUSDT\nFILUSDT hanya pembanding.'
  with self.assertRaisesRegex(ReplyIncomplete,'DECISION_CONFLICT'):
   screening_interpretation(reply,*bound(reply,['FILUSDT'],count=1))
  for reply in ('{"symbols":["FILUSDT","ATOMUSDT"],"comparison":"BTCUSDT"}',
   '[{"COIN":"FILUSDT Perpetual","comparison":"BTCUSDT"},{"COIN":"ATOMUSDT Perpetual"}]',
   'Berikut pilihan akhir saya:\n```json\n[{"COIN":"FILUSDT Perpetual","comparison":"BTCUSDT"},{"COIN":"ATOMUSDT Perpetual"}]\n```'):
   with self.subTest(json_reply=reply),self.assertRaisesRegex(ReplyIncomplete,'DECISION_CONFLICT'):
    screening_interpretation(reply,*bound(reply,['BTCUSDT','ATOMUSDT']))

 def test_existing_catalog_guard_still_rejects_unknown_symbol(self):
  from worker.neuroapi import selections
  from worker.core import Review
  reply='Pilihan final saya UNKNOWNUSDT.'
  output=screening_interpretation(reply,*bound(reply,['UNKNOWNUSDT'],count=1))
  with self.assertRaisesRegex(Review,'INVALID_SCREENING_SYMBOL'):selections(output,{'FILUSDT':{}},1)

class SemanticScreeningHookTests(unittest.TestCase):
 def setup_hook(self,reply):
  payload=fixtures.request();_,payload['output_schema']=screening_contract(2)
  payload['context']={'requested_count':2,'excluded_symbols':['BTCUSDT']}
  case=fixtures.ComposedMaterialGateTests();case.harness(payload);self.addCleanup(case.doCleanups)
  case.bridge.initial=reply
  case.reasoner.request.side_effect=lambda request:receipt(request,['FILUSDT','ATOMUSDT'])
  return case,payload

 def test_valid_semantic_selection_never_sends_a_reformat_question_and_keeps_native_reply(self):
  reply='BTCUSDT pembanding saja; pilihan akhir saya FILUSDT dan ATOMUSDT karena momentum serta struktur.'
  with self.assertRaises(ReplyIncomplete):parse_screening_reply(reply)
  case,payload=self.setup_hook(reply)
  result=case.hook.ask(payload,lambda:True,deadline=80)
  self.assertEqual(result['output'],{'symbols':['FILUSDT','ATOMUSDT']})
  self.assertEqual(result['assistant_text'],reply);self.assertEqual(case.bridge.clicks,1)
  case.reasoner.request.assert_called_once();case.converter.assert_not_called()
  request=case.reasoner.request.call_args.args[0]
  self.assertEqual(request['conversation_context']['turns'],case.bridge._turns())
  self.assertEqual(request['conversation_context']['native_operation'],payload['operation'])

 def test_actual_bare_json_selection_needs_no_repeat_send_or_model_and_has_no_setup_output(self):
  row=json.loads((Path(__file__).parent/'fixtures/neurobro_screening_alias_20261114.json').read_text())
  reply=row['reply'];symbols=row['mini_decision']['symbols'];case,payload=self.setup_hook(reply)
  case.reasoner.request.side_effect=lambda request:receipt(request,symbols)
  result=case.hook.ask(payload,lambda:True,deadline=80)
  self.assertEqual(result['output'],{'symbols':symbols})
  self.assertEqual(result['assistant_text'],reply)
  self.assertEqual(result['chart_evidence'],[])
  self.assertEqual(case.bridge.clicks,1)
  case.reasoner.request.assert_called_once();case.converter.assert_not_called()

 def test_normal_result_carries_only_actual_sealed_done_review_and_unchanged_native_text(self):
  from agent.native_analysis_receipt import read_reviews
  case,payload=self.setup_hook('Pilihan akhir saya FILUSDT dan ATOMUSDT; BTCUSDT hanya pembanding.')
  payload.update(operation='2026-11-05:robot-v9:0:screening:0:2')
  payload['marker']='HARUN_'+hashlib.sha256(payload['operation'].encode()).hexdigest()[:32]
  case.hook.daily_room.day='2026-11-05';case.hook.daily_room.room_id='a'*32
  case.hook.daily_room.conversation_id='neurobro:2026-11-05:'+'a'*32
  case.reasoner.supports_screening_receipt_lookup=True;stored=[None]
  def model(request):
   response=receipt(request,['FILUSDT','ATOMUSDT'])
   memo={k:v for k,v in request.items()if k not in('deadline_epoch','conversation_context')}
   stored[0]={'result':response,'operation':{'operation_id':'delegated-model:'+request['request_id'],
    'kind':'DELEGATED_MODEL_DIALOGUE','request_hash':digest(memo),'state':'DONE',
    'result':json.dumps(response,sort_keys=True,separators=(',',':')),'updated_at':1793864323.0}}
   return response
  case.reasoner.request.side_effect=model
  case.reasoner.completed_screening=Mock(side_effect=lambda request:copy.deepcopy(stored[0]))
  result=case.hook.ask(payload,lambda:True,deadline=80)
  proof=result['screening_interpretation'];entries=read_reviews(case.hook.daily_room.store.root,payload)
  self.assertEqual(proof['review_receipt'],entries[0])
  self.assertEqual(proof['turns'],case.bridge._turns())
  self.assertEqual(proof['assistant_sha256'],hashlib.sha256(result['assistant_text'].encode()).hexdigest())
  self.assertEqual(proof['review_receipt']['value']['response'],stored[0]['result'])
  self.assertEqual(proof['review_receipt']['value']['model_operation'],stored[0]['operation'])
  self.assertEqual(result['output'],{'symbols':['FILUSDT','ATOMUSDT']})
  self.assertEqual(result['assistant_text'],case.bridge.initial);self.assertEqual(case.bridge.clicks,1)
  case.reasoner.request.assert_called_once();self.assertEqual(case.reasoner.completed_screening.call_count,2)

 def test_identical_already_answered_clarification_is_not_sent_again(self):
  reply='Belum ada pilihan final antara FILUSDT dan ATOMUSDT.'
  case,payload=self.setup_hook(reply);case.bridge.final=reply
  question='Coin mana yang menjadi pilihan akhir?'
  case.reasoner.request.side_effect=lambda request:receipt(request,[],action='CLARIFY',question=question)
  with self.assertRaises(fixtures.OutcomeUnknown):case.hook.ask(payload,lambda:True,deadline=80)
  self.assertEqual(case.bridge.clicks,2);self.assertEqual(case.reasoner.request.call_count,2)
  from agent.native_data_files import final_json_prompt
  rendered=final_json_prompt(payload,question)
  self.assertEqual([r['text']for r in case.bridge.messages if r['role']=='native_user_role'].count(rendered),1)
  self.assertNotIn('HOLD',[r['text']for r in case.bridge.messages])

 def test_excluded_actual_choice_gets_one_replacement_question_then_updated_natural_selection(self):
  from agent.native_data_files import final_json_prompt
  from agent.neurobro_reply import screening_excluded_followup
  from worker.screening_response_recovery import _matches_rendered_screening_followup
  rows=json.loads((Path(__file__).parent/'fixtures/neurobro_screening_semantic_20261110.json').read_text())['replies']
  first=next(r['reply']for r in rows if r['characters']==1413)
  updated=next(r['reply']for r in rows if r['characters']==831)
  case,payload=self.setup_hook(first);payload['context']['excluded_symbols']=['LTCUSDT'];case.bridge.final=updated
  case.reasoner.request.side_effect=lambda request:receipt(request,
   ['FILUSDT','LTCUSDT']if request['reply']==first else['FILUSDT','ATOMUSDT'])
  result=case.hook.ask(payload,lambda:True,deadline=80)
  self.assertEqual(result['output'],{'symbols':['FILUSDT','ATOMUSDT']});self.assertEqual(result['assistant_text'],updated)
  self.assertEqual(case.bridge.clicks,2);self.assertEqual(case.reasoner.request.call_count,2)
  messages=case.bridge._turns();question=messages[2]['text']
  self.assertIn('Mohon nyatakan pilihan final',question);self.assertNotIn('LTCUSDT',question)
  request=case.reasoner.request.call_args_list[0].args[0]
  symbols=['FILUSDT','LTCUSDT'];prior=(request,receipt(request,symbols))
  historical=final_json_prompt(payload,screening_excluded_followup(payload,symbols,2))
  self.assertIn('LTCUSDT sudah dikecualikan',historical)
  for candidate in (question,historical):
   self.assertTrue(_matches_rendered_screening_followup(payload,messages[:2],candidate,2,prior))
  self.assertEqual(case.reasoner.request.call_args.args[0]['conversation_context']['turns'],case.bridge._turns())

 def test_initial_mini_cannot_send_a_source_attributed_historical_exclusion(self):
  from agent.native_analysis_receipt import read_reviews
  from agent.native_data_files import final_json_prompt
  from agent.native_received_screening import _rendered_review_followups
  from worker.screening_response_recovery import _matches_rendered_screening_followup
  first='LTCUSDT adalah coin yang tadi dibahas. Saya belum menetapkan pilihan baru.'
  question='Jangan mengulang coin LTCUSDT, apa pilihan akhir?'
  case,payload=self.setup_hook(first)
  day='2026-11-05';room_id='a'*32;operation=day+':robot-v9:0:screening:0:2'
  prompt,schema=screening_contract(2)
  body=dict(operation=operation,marker='HARUN_'+hashlib.sha256(operation.encode()).hexdigest()[:32],
   provider='NEUROBRO_WEB',contract_version='neurobro-browser-decision-v2',prompt=prompt,output_schema=schema,context=None)
  payload.clear();payload.update(body,request_sha256=digest(body))
  case.hook.daily_room.day=day;case.hook.daily_room.room_id=room_id
  case.hook.daily_room.conversation_id='neurobro:'+day+':'+room_id
  case.bridge.final='COIN: FILUSDT, ATOMUSDT'
  case.reasoner.supports_screening_receipt_lookup=True;completed={}
  def model(request):
   response=(receipt(request,[],action='CLARIFY',question=question) if request['reply']==first
    else receipt(request,['FILUSDT','ATOMUSDT']))
   memo={key:value for key,value in request.items() if key not in ('deadline_epoch','conversation_context')}
   completed[request['request_id']]={'result':response,'operation':{'operation_id':'delegated-model:'+request['request_id'],
    'kind':'DELEGATED_MODEL_DIALOGUE','request_hash':digest(memo),'state':'DONE',
    'result':json.dumps(response,sort_keys=True,separators=(',',':')),'updated_at':1793864323.0}}
   return response
  case.reasoner.request.side_effect=model
  case.reasoner.completed_screening=Mock(side_effect=lambda request:copy.deepcopy(completed.get(request['request_id'])))
  self.assertEqual(case.hook.ask(payload,lambda:True,deadline=80)['output'],{'symbols':['FILUSDT','ATOMUSDT']})
  self.assertEqual(case.bridge.clicks,2)
  rows=case.bridge._turns();sent=rows[2]['text'];historical=final_json_prompt(payload,question)
  self.assertNotIn('LTCUSDT',rows[0]['text']);self.assertNotIn('LTCUSDT',sent)
  self.assertIn('Mohon nyatakan pilihan final untuk dua coin',sent)
  review=next(entry['value'] for entry in read_reviews(case.hook.daily_room.store.root,payload)
   if entry['value']['request']['reply']==first)
  self.assertEqual(review['response']['decision']['question'],question)
  self.assertEqual(_rendered_review_followups(review,rows[:2],payload,dict(day=day,room_id=room_id)),{sent,historical})
  prior=(review['request'],review['response'])
  for candidate in (sent,historical):
   self.assertTrue(_matches_rendered_screening_followup(payload,rows[:2],candidate,2,prior))
   self.assertFalse(_matches_rendered_screening_followup(payload,rows[:2],candidate+' LTCUSDT',2,prior))

 def test_mini_cannot_add_exclusions_to_a_new_screening_draft(self):
  case,payload=self.setup_hook('COIN: FILUSDT, LTCUSDT')
  payload['context'].update(excluded_symbols=['LTCUSDT'],public_excluded_symbols=[])
  case.reasoner.compose.side_effect=lambda request:receipt(request,[],action='PROMPT',
   question='Pilih coin dan jangan mengulang LTCUSDT.')
  with self.assertRaises(fixtures.NotSubmitted):case.hook.ask(payload,lambda:True,deadline=80)
  self.assertEqual(case.bridge.clicks,0)

 def test_new_screening_followup_names_only_public_exclusions(self):
  from worker.screening_response_recovery import _matches_rendered_screening_followup
  first='COIN: FILUSDT, LTCUSDT';updated='COIN: FILUSDT, ATOMUSDT'
  for public in ([],['LTCUSDT']):
   with self.subTest(public=public):
    case,payload=self.setup_hook(first);case.bridge.final=updated
    payload['context'].update(excluded_symbols=['LTCUSDT'],public_excluded_symbols=public)
    case.reasoner.request.side_effect=lambda request:receipt(request,
     ['FILUSDT','LTCUSDT']if request['reply']==first else['FILUSDT','ATOMUSDT'])
    result=case.hook.ask(payload,lambda:True,deadline=80)
    self.assertEqual(result['output'],{'symbols':['FILUSDT','ATOMUSDT']})
    self.assertEqual(case.bridge.clicks,2)
    messages=case.bridge._turns();question=messages[2]['text']
    self.assertNotIn('jangan mengulang',messages[0]['text'])
    self.assertNotIn('LTCUSDT',messages[0]['text'])
    self.assertEqual('LTCUSDT' in question,bool(public))
    self.assertEqual('posisi atau limit entry aktif' in question,bool(public))
    self.assertNotIn('coin yang dikecualikan',question)
    request=case.reasoner.request.call_args_list[0].args[0]
    prior=(request,receipt(request,['FILUSDT','LTCUSDT']))
    self.assertTrue(_matches_rendered_screening_followup(payload,messages[:2],question,2,prior))
    self.assertFalse(_matches_rendered_screening_followup(payload,messages[:2],question+'\nLTCUSDT',2,prior))

 def test_new_mini_clarification_removes_cross_turn_exclusion_directives_only(self):
  from agent.native_data_files import final_json_prompt
  from worker.screening_response_recovery import _matches_rendered_screening_followup
  first='LTCUSDT masih perlu dibandingkan. Belum ada pilihan akhir.'
  final='COIN: FILUSDT, ATOMUSDT'
  for question, neutral in (
   ('Pesannya “jangan mengulang coin”. Mana pilihan akhirnya?',True),
   ('Hindari coin yang sudah dibahas dan nyatakan pilihan akhir.',True),
   ('Kecualikan LTCUSDT dan pilih alternatif.',True),
   ('Coin mana yang menjadi pilihan akhir?',False),
  ):
   with self.subTest(question=question):
    case,payload=self.setup_hook(first);case.bridge.final=final
    payload['context'].update(excluded_symbols=['LTCUSDT'],public_excluded_symbols=[])
    case.reasoner.request.side_effect=lambda request: (receipt(request,[],action='CLARIFY',question=question)
     if request['reply']==first else receipt(request,['FILUSDT','ATOMUSDT']))
    result=case.hook.ask(payload,lambda:True,deadline=80)
    self.assertEqual(result['output'],{'symbols':['FILUSDT','ATOMUSDT']})
    self.assertEqual(case.bridge.clicks,2)
    messages=case.bridge._turns();sent=messages[2]['text']
    self.assertEqual(question in sent,not neutral)
    self.assertEqual('Mohon nyatakan pilihan final' in sent,neutral)
    request=case.reasoner.request.call_args_list[0].args[0]
    prior=(request,receipt(request,[],action='CLARIFY',question=question))
    self.assertTrue(_matches_rendered_screening_followup(payload,messages[:2],sent,2,prior))
    legacy=copy.deepcopy(payload);legacy['context'].pop('public_excluded_symbols')
    self.assertTrue(_matches_rendered_screening_followup(legacy,messages[:2],final_json_prompt(legacy,question),2,prior))

 def test_missing_coin_count_gets_capacity_feedback_instead_of_reformatting(self):
  first='Pilihan final saya FILUSDT.';updated='Pilihan final saya FILUSDT dan ATOMUSDT.'
  case,payload=self.setup_hook(first);case.bridge.final=updated
  case.reasoner.request.side_effect=lambda request:receipt(request,['FILUSDT']if request['reply']==first else['FILUSDT','ATOMUSDT'])
  result=case.hook.ask(payload,lambda:True,deadline=80)
  self.assertEqual(result['output'],{'symbols':['FILUSDT','ATOMUSDT']});self.assertEqual(case.bridge.clicks,2)
  self.assertIn('dua coin',case.bridge.messages[2]['text']);self.assertIn('lengkapi',case.bridge.messages[2]['text'])
  self.assertNotIn('bentuk COIN:',case.bridge.messages[2]['text'])

 def test_screening_choices_continue_through_existing_four_file_analysis_gate(self):
  from agent.native_data_files import deliver_market_data_files
  from agent.native_market_context import convert_native_market_context
  from agent.neurobro_reply import parse_reply_for_payload
  from tests.test_native_file_reply import FourFileNativeReplyTests
  from tests.test_agent_closed_candles_200 import NOW
  from worker.neuroapi import SETUP_SCHEMA_V4
  # Controlled transport fixtures only: the existing PNG/CSV delivery gate is
  # exercised; no website, model, account, scheduler, or order endpoint is used.
  for sides in (('LONG','SHORT'),('HOLD','HOLD')):
   case,screen_payload=self.setup_hook('Pilihan final saya FILUSDT dan ATOMUSDT; BTCUSDT hanya pembanding.')
   screened=case.hook.ask(screen_payload,lambda:True,deadline=80)
   self.assertEqual(case.bridge.clicks,1);case.reasoner.request.assert_called_once()
   for symbol,side in zip(screened['output']['symbols'],sides):
    with self.subTest(symbol=symbol,side=side):
     fixture=FourFileNativeReplyTests();bridge,client,hook,payload=fixture.setup()
     payload.update(operation='offline-analysis:'+symbol,prompt='Analisis '+symbol+' memakai empat lampiran Futures.',
                    output_schema=copy.deepcopy(SETUP_SCHEMA_V4))
     payload['context']['symbol']=symbol
     for frame in payload['context']['timeframes'].values():frame['symbol']=symbol
     levels=(None,None,None)if side=='HOLD'else('65000','65200','64900')if side=='LONG'else('65000','64800','65100')
     bridge.answer=json.dumps(dict(COIN=symbol,ARAH=side,ENTRY=levels[0],TP=levels[1],SL=levels[2]))
     hook.native.exact_json=lambda answer,marker:parse_reply_for_payload(answer,payload)
     expected=deliver_market_data_files(payload['context'],now=NOW)
     def understand(request):
      self.assertEqual(request['phase'],'ANALYSIS');self.assertEqual(request['market_context']['symbol'],symbol)
      self.assertEqual(bridge.sent,1)
      self.assertEqual(bridge._turns()[0]['attachments'],['15m.png','1h.png']+[r['name']for r in expected])
      self.assertEqual(bridge.files,[{k:r[k]for k in('name','mimeType','buffer')}for r in expected])
      self.assertEqual({tf:len(rows)for tf,rows in request['market_context']['candles'].items()},{'1h':200,'15m':200})
      return receipt(request,[],action='HOLD'if side=='HOLD'else'COMPLETE')
     client.request.side_effect=understand
     before=copy.deepcopy(payload);result=hook.ask(payload,lambda:True,deadline=80)
     self.assertEqual(payload,before);self.assertEqual(result['assistant_text'],bridge.answer)
     self.assertEqual(result['output']['symbol'],symbol);self.assertEqual(result['output']['side'],side)
     if side!='HOLD':
      self.assertEqual(str(result['output']['limit_entry']),levels[0])
      self.assertEqual(str(result['output']['stop_loss']),levels[2])
     self.assertEqual(bridge.sent,1)
     # Source-authored market HOLD is terminal without a paid interpretation;
     # it still passes the same real four-file witness checks below.
     if side=='HOLD':client.request.assert_not_called()
     else:client.request.assert_called_once()
     self.assertEqual(bridge._turns()[0]['attachments'],['15m.png','1h.png']+[r['name']for r in expected])
     self.assertEqual(bridge.files,[{k:r[k]for k in('name','mimeType','buffer')}for r in expected])
     self.assertEqual(bridge.actions,['native-png-upload','plus','File','choose-csv'])
     self.assertEqual(len(bridge.data_file_deliveries),1)
     self.assertTrue(bridge.data_file_deliveries[0]['preview_verified'])
     projected=convert_native_market_context(payload['context'],now=NOW)
     self.assertEqual({tf:len(rows)for tf,rows in projected['candles'].items()},{'1h':200,'15m':200})

if __name__=='__main__':unittest.main()
