"""Offline regression for the OUSDT queue stall. No provider or order transport."""
import json
import re
import time
import unittest
from unittest.mock import Mock, patch

from agent.native_data_files import (deliver_market_data_files, final_json_prompt, render_short_prompt,
                                     CONTEXT_SEPARATOR, SCHEMA_SEPARATOR)
from agent.neurobro_reply import public_analysis_prompt
from tests import test_analysis_response_recovery as native, test_top50_release as ranked
from tests.test_dynamic_market_policy import FakeAccount
from tests.test_fee_only_sl_risk import frozen_rules
from tests.test_native_gateway_owner_revision import gateway
from worker import top50_screening as ranking
from worker.analysis import analysis_context
from worker.analysis_response_recovery import recover_received_analysis
from worker.binance_private import COMMISSION_PATH, SYMBOL_PATHS, _query_options
from worker.core import D, DYNAMIC_RISK_MODEL, DYNAMIC_REWARD_RISK_POLICY, Review, preflight, risk_check
from worker.diagnostics import OPERATION_PATTERN
from worker.futures_top50 import freeze_snapshot
from worker.market import Market, INTERVALS
from worker.neuroapi import SETUP_SCHEMA_V4, setup
from worker.pnl_calendar import SYMBOL as PNL_SYMBOL
from worker.provenance import digest


SYMBOL = 'OUSDT'
OP = native.CYCLE + ':analysis-v9:' + SYMBOL


class SingleBaseSymbol(unittest.TestCase):
    def test_public_market_to_native_risk_and_intent_validation(self):
        for symbol in (SYMBOL, '1USDT', 'HYPEUSDT'):
            with self.subTest(symbol=symbol):
                self.check_market_and_intent(symbol)

    def check_market_and_intent(self, symbol):
        now = int(time.time())
        market = Market(lookback=201, clock=lambda: now)
        contract = dict(symbol=symbol, status='TRADING', contractType='PERPETUAL', quoteAsset='USDT',
            marginAsset='USDT', orderTypes=['LIMIT'], filters=[
                dict(filterType='LOT_SIZE', stepSize='0.01', minQty='0.01', maxQty='1000'),
                dict(filterType='PRICE_FILTER', tickSize='0.01', minPrice='0.01', maxPrice='10000')])

        def get(path, params=''):
            if path == 'exchangeInfo':
                return dict(symbols=[contract])
            if path == 'time':
                return dict(serverTime=now * 1000)
            if path == 'premiumIndex':
                self.assertEqual(params, f'symbol={symbol}')
                return dict(symbol=symbol, markPrice='100', time=now * 1000)
            if path == 'depth':
                self.assertEqual(params, f'symbol={symbol}&limit=1000')
                return dict(lastUpdateId=10, bids=[['99.99','1000']], asks=[['100.01','1000']])
            self.assertEqual(path, 'klines')
            tf = dict(pair.split('=') for pair in params.split('&'))['interval']
            self.assertEqual(params, f'symbol={symbol}&interval={tf}&limit=201')
            step = INTERVALS[tf]
            current = now * 1000 // step * step
            return [[stamp,'100','100.01','99.99','100','1',stamp+step-1,0,0,0,0,0]
                    for stamp in range(current - 200 * step, current + step, step)]

        market.get = get
        self.assertIn(symbol, market.catalog())
        context, rules = analysis_context(market, symbol, '3.45', FakeAccount(now), policy=DYNAMIC_RISK_MODEL)
        self.assertEqual(context['symbol'], symbol)
        for path in SYMBOL_PATHS:
            self.assertEqual(_query_options(path, symbol, {}, now * 1000), [('symbol', symbol)])
        value = dict(symbol=symbol, side='LONG', limit_entry=100, stop_loss=99, take_profit=101, risk_reward=1)
        signal = setup(value, symbol, require_declared_rr=False, require_gross_rr=False)
        plan = risk_check(signal, rules, D('3.45'), risk_model=DYNAMIC_RISK_MODEL,
                          reward_risk_policy=DYNAMIC_REWARD_RISK_POLICY)
        preflight(plan, rules, D('3.45'))
        plan['sizing_rules'] = frozen_rules(rules)
        plan['provenance'] = {'payload_sha256': digest(plan)}
        intent = gateway.build_intent(plan, native.CYCLE + ':analysis-v9:' + symbol)
        check = gateway.OrderGateway.__new__(gateway.OrderGateway)._validate_intent
        check(intent)
        with self.assertRaises(Review):
            check(dict(intent, symbol='ETHUSDT'))
        self.assertEqual(intent['symbol'], symbol)
        self.assertEqual(intent['protection']['take_profit'], plan['tp'])
        self.assertNotEqual(D(plan['tp']), signal.tp)
        self.assertTrue(PNL_SYMBOL.fullmatch(symbol))

    def test_bad_symbols_still_fail_before_io(self):
        market = Market(transport=Mock())
        for symbol in ('USDT', '_USDT', 'oUSDT', 'OUSDC', 'O/USDT', 'A'*19+'USDT', 'OUSDT\n'):
            with self.subTest(symbol=symbol):
                for read in (market.mark, market.depth):
                    with self.assertRaisesRegex(Review, 'INVALID_SYMBOL'):
                        read(symbol)
                with self.assertRaises(ValueError):
                    _query_options(COMMISSION_PATH, symbol, {}, 10000)
                self.assertIsNone(re.fullmatch(OPERATION_PATTERN, native.CYCLE + ':analysis-v9:' + symbol))
        market.transport.assert_not_called()

    def test_ranked_native_hold_recovers_once_then_advances_after_restart(self):
        case = ranked.RankedCoordinatorTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        f = case.fixture
        case.catalog[SYMBOL] = dict(case.catalog.pop('BTCUSDT'), symbol=SYMBOL)
        case.rows[0]['symbol'] = SYMBOL
        snapshot = freeze_snapshot(ranked.AT, {'symbols': list(case.catalog.values())}, case.rows, checked_at=ranked.AT)
        self.assertEqual(snapshot['ranking'][0][0], SYMBOL)
        self.assertRegex(OP, OPERATION_PATTERN)
        binding = dict(operation=OP, cycle=native.CYCLE, symbol=SYMBOL, rank=1, day=native.DAY, sha=snapshot['sha'])
        data = json.loads(json.dumps(f.data).replace('BTCUSDT', SYMBOL))
        data.update(top50_rank=binding, top50_day=dict(mode=ranking.MODE, snapshot=snapshot, next_idx=0,
                                                      bindings={'1': binding}, outcomes={}))
        f.context = json.loads(json.dumps(f.context).replace('BTCUSDT', SYMBOL))
        f.body, serialized, f.request_hash = f.source.request_body(OP, ranking.prompt(SYMBOL), SETUP_SCHEMA_V4, f.context)
        f.payload = dict(f.body, request_sha256=f.request_hash)
        files = deliver_market_data_files(f.context, now=native.NOW)
        self.assertEqual([(item['symbol'], item['timeframe'], item['closed_count']) for item in files],
                         [(SYMBOL, '15m', 200), (SYMBOL, '1h', 200)])
        original = f.body['prompt'] + CONTEXT_SEPARATOR + 'fixture' + SCHEMA_SEPARATOR + f.body['marker']
        rendered = render_short_prompt(f.payload, original, files, now=native.NOW)
        final = final_json_prompt(f.payload, rendered)
        self.assertEqual(final, public_analysis_prompt(f.payload))
        self.assertNotIn(f.body['marker'], final)
        f.db.execute('UPDATE robot_cycles SET data=?', (json.dumps(data),))
        f.db.execute('UPDATE robot_jobs SET operation=?,symbol=?', (OP, SYMBOL))
        f.db.execute('UPDATE robot_candidates SET id=?,symbol=?', (OP, SYMBOL))
        f.db.execute('UPDATE api_requests SET operation=?,body_hash=?', (OP, f.request_hash))
        f.db.execute('UPDATE research_browser_requests SET operation=?,request_sha256=?,marker=?,request_body=?',
                     (OP, f.request_hash, f.body['marker'], serialized))
        with patch.object(native, 'OP', OP):
            envelope = f.fixture(reply='COIN: OUSDT\nARAH: HOLD', symbol=SYMBOL)
            for _ in range(2):
                self.assertEqual(recover_received_analysis(f.provider, envelope, now=native.NOW), 'RESUME_CACHED')
            module, co = f.coordinator()
            case.install(module, co)
            co.neuro.ask = co.neuro.observe_received_analysis = f.forbid
            self.assertEqual(case.tick(module, co)['bot_status'], 'HOLD')
            module, restarted = f.coordinator()
            case.install(module, restarted)
            restarted.analyze = Mock(return_value={'bot_status':'ANALYZING'})
            self.assertEqual(case.tick(module, restarted)['wait_reason'], 'TOP50_RANK_COMPLETE')
            self.assertEqual(case.tick(module, restarted)['bot_status'], 'ANALYZING')
            self.assertEqual(restarted.analyze.call_args.args[2], 'HYPEUSDT')
            self.assertEqual(case.snapshot()['outcomes'], {'1':'HOLD'})
            self.assertEqual(f.db.execute('SELECT COUNT(*) FROM research_browser_responses').fetchone()[0], 1)
            self.assertEqual(f.db.execute('SELECT COUNT(*) FROM order_intents WHERE candidate_id=?', (OP,)).fetchone()[0], 0)
