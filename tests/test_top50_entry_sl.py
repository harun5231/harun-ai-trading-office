"""Offline owner ENTRY/SL projection, recovered receipts and native risk handoff."""
import copy
from dataclasses import replace
import json
import sys
import unittest

from tests import test_analysis_response_recovery as native
from tests import test_fee_only_sl_risk as pricing
from tests.test_native_gateway_owner_revision import gateway
from worker import top50_screening as ranking
from worker.analysis_response_recovery import _top50_mini_review, recover_received_analysis
from worker.core import D, Review, RISK_MODEL, NORMALIZED_REWARD_RISK_POLICY, risk_check, preflight
from worker.neuroapi import SETUP_SCHEMA, SETUP_SCHEMA_V4, canonical_output, setup
from worker.provenance import digest

SYMBOL = 'BTCUSDT'


def bound_setup(result):
    return setup(result, SYMBOL, require_declared_rr=False, require_gross_rr=False)


def source(side):
    return dict(symbol=SYMBOL, side=side, limit_entry=100,
                stop_loss=99 if side=='LONG' else 101, take_profit=None, risk_reward=None)


def rules_for_btc():
    rules = pricing.FeeOnlySLRiskTests().rules()
    return replace(rules, fee_symbol=SYMBOL, leverage_brackets=dict(rules.leverage_brackets, symbol=SYMBOL),
                   dynamic_cost_evidence=dict(rules.dynamic_cost_evidence, symbol=SYMBOL))


class RankedEntrySLTests(unittest.TestCase):
    def test_only_entry_and_structural_stop_are_requested(self):
        prompt = ranking.prompt(SYMBOL)
        self.assertIn('Boleh sertakan TP sebagai rekomendasi jika tersedia.', prompt)
        self.assertNotRegex(prompt, r'(?i)Acuan percakapan|HARUN_|\b(RR|risk|reward|quantity)\b|1\s*:\s*2|\[COIN\]')
        for phrase in ('swing high/low','likuiditas','volatilitas','wick','false breakout',
                       'invalidasi','Lampiran: chart asli 1H/15M.'):
            self.assertIn(phrase, prompt)
        self.assertNotIn('CSV',prompt.upper())
        setup_text, hold_text = [json.loads(s) for s in prompt.splitlines() if s.startswith('{')]
        self.assertEqual(setup_text, dict(COIN=SYMBOL, ARAH='LONG/SHORT', ENTRY='harga', SL='harga'))
        self.assertEqual(hold_text, dict(COIN=SYMBOL, ARAH='HOLD', ENTRY=None, SL=None))
        for exact in (prompt, ranking.ADVISORY_CSV_PROMPT.replace('[COIN]', SYMBOL),
                      ranking.ENTRY_SL_PROMPT.replace('[COIN]', SYMBOL), ranking.LEGACY_PROMPT.replace('[COIN]', SYMBOL)):
            fields = dict(operation=native.OP, context=dict(symbol=SYMBOL))
            self.assertTrue(_top50_mini_review(dict(fields, prompt=exact)))
            self.assertFalse(_top50_mini_review(dict(fields, prompt=exact+'?')))

    def test_both_directions_preserve_prices_and_existing_risk_math(self):
        pricing_test = pricing.FeeOnlySLRiskTests()
        for side in ('LONG','SHORT'):
            for target in ('1.75','4.32'):
                with self.subTest(side=side,target=target):
                    output = source(side)
                    self.assertEqual(json.loads(canonical_output(output,SETUP_SCHEMA_V4)), output)
                    signal = bound_setup(output)
                    self.assertIsNone(signal.tp)
                    rules = rules_for_btc()
                    plan = pricing_test.plan(signal=signal, target=target, rules=rules)
                    original = replace(signal, tp=D('100.1' if side=='LONG' else '99.9'))
                    baseline = pricing_test.plan(signal=original, target=target, rules=rules)
                    for key in ('entry','sl','tp','quantity','risk','execution_tp','leverage','cost_evidence'):
                        self.assertEqual(plan[key], baseline[key])
                    self.assertIsNone(plan['neurobro_tp'])
                    self.assertIsNone(plan['tp_normalization']['model_tp'])
                    self.assertIsNone(plan['tp_normalization']['model_gross_rr'])
                    pricing_test.assert_price_target(plan,rules)
                    preflight(plan,rules,D(target))
                    plan['sizing_rules'] = pricing.frozen_rules(rules)
                    plan['provenance'] = {'payload_sha256':digest(plan)}
                    intent = gateway.build_intent(plan,native.OP)
                    check = gateway.OrderGateway.__new__(gateway.OrderGateway)._validate_intent
                    check(intent)
                    self.assertEqual(intent['protection']['take_profit'],plan['tp'])
                    tampered = copy.deepcopy(intent)
                    tampered['protection']['take_profit'] = '150'
                    with self.assertRaises(Review):
                        check(tampered)

    def test_old_contracts_and_invalid_or_partial_data_are_rejected(self):
        value = source('LONG')
        with self.assertRaises(Review):
            setup(value,SYMBOL)
        with self.assertRaises(Review):
            canonical_output(value,SETUP_SCHEMA)
        with self.assertRaises(Review):
            risk_check(bound_setup(value),rules_for_btc(),D('3'),risk_model=RISK_MODEL,
                       reward_risk_policy=NORMALIZED_REWARD_RISK_POLICY)
        for attr in (dict(limit_entry=None),dict(stop_loss=None),dict(limit_entry=False),
                     dict(stop_loss=100),dict(stop_loss=101),dict(side='SHORT'),
                     dict(symbol='ETHUSDT'),dict(side='HOLD'),dict(take_profit=102),dict(risk_reward=2)):
            with self.subTest(changes=attr), self.assertRaises(Review):
                bound_setup(dict(value,**attr))
        for attr in (dict(stop_loss=D('99.001')),dict(limit_entry=D('100.001'))):
            with self.subTest(changes=attr),self.assertRaises(Review):
                pricing.FeeOnlySLRiskTests().plan(signal=bound_setup(dict(value,**attr)),rules=rules_for_btc())

    def test_recovered_four_key_reply_keeps_immutable_receipt_and_recomputable_provenance(self):
        f=native.AnalysisResponseRecoveryTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.body, serialized, f.request_hash = f.source.request_body(
            native.OP,ranking.prompt(SYMBOL),SETUP_SCHEMA_V4,f.context)
        f.payload=dict(f.body,request_sha256=f.request_hash)
        f.db.execute('UPDATE api_requests SET body_hash=?',(f.request_hash,))
        f.db.execute('UPDATE research_browser_requests SET request_sha256=?,request_body=?',
                     (f.request_hash,serialized))
        reply=('SL di bawah swing low dan area sapuan likuiditas.\n'
               '{"COIN":"BTCUSDT","ARAH":"LONG","ENTRY":"100","SL":"99"}')
        envelope=f.fixture(reply=reply)
        self.assertEqual(recover_received_analysis(f.provider,envelope,now=native.NOW),'RESUME_CACHED')
        f.provider.require_key=f.forbid
        value=f.provider.ask(native.OP,ranking.prompt(SYMBOL),SETUP_SCHEMA_V4,bound_setup,f.context)
        self.assertEqual(value,source('LONG'))
        self.assertEqual(f.row('research_browser_responses')['assistant_text'],reply)
        name='worker.ranked_entry_sl_provenance'
        actual=native.native_module(name,native.ROOT/'vps_native/worker/robot_provenance.py')
        self.addCleanup(sys.modules.pop,name,None)
        rules=rules_for_btc()
        plan=pricing.FeeOnlySLRiskTests().plan(signal=bound_setup(value),target='3.45',rules=rules)
        plan['sizing_rules']=pricing.frozen_rules(rules)
        actual.stamp(f.db,plan,native.OP)
        self.assertTrue(actual.verify(f.db,plan,native.OP))
        for key in ('model_tp','model_gross_rr','model_entry','model_sl','execution_tp'):
            modified=copy.deepcopy(plan)
            modified['tp_normalization'][key]='110'
            with self.subTest(key=key),self.assertRaises(Review):
                actual.stamp(f.db,modified,native.OP)
        prior=dict(f.body,prompt=ranking.LEGACY_PROMPT.replace('[COIN]',SYMBOL))
        f.db.execute('UPDATE research_browser_requests SET request_body=?',(json.dumps(prior),))
        with self.assertRaises(Review):
            actual.verify(f.db,plan,native.OP)
