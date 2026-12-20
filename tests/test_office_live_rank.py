"""Exercise the read-only Office projection against native SQLite receipts."""
from datetime import datetime, timezone
import hashlib
import json
import unittest

from tests import test_top50_stale_completion as native
from tests.test_native_login_notice import load_worker
from worker.futures_top50 import freeze_snapshot


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class OfficeRankTests(unittest.TestCase):
    def setUp(self):
        self.api = load_worker()
        self.case = native.RankedStaleCompletionTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.db = self.case.db

    def test_complete_stale_replies_are_not_decisions_but_validation_rejections_are(self):
        self.case.direct(side='SHORT', received=native.BOUNDARY-10)
        self.assertEqual(self.api.office_rankings(self.db), [])
        self.db.execute("UPDATE api_requests SET failure_code='VALIDATION_REJECTED'")
        self.assertEqual(self.api.office_rankings(self.db), [])
        self.db.execute("UPDATE robot_candidates SET failure_code='VALIDATION_REJECTED'")
        self.db.execute('PRAGMA query_only=ON')
        before = self.db.total_changes
        self.assertEqual(self.api.office_rankings(self.db), [dict(rank=34, symbol='BTCUSDT', status='SHORT')])
        self.assertEqual(self.db.total_changes, before)

    def test_rank_requires_original_operation_and_receipt(self):
        self.case.direct()
        self.db.execute("UPDATE robot_candidates SET status='HOLD',failure_code=NULL")
        self.db.execute("UPDATE api_requests SET failure_code=NULL")
        self.assertEqual(self.api.office_rank(self.db, native.OP, 'BTCUSDT'), 34)
        self.assertIsNone(self.api.office_rank(self.db, native.OP, 'ETHUSDT'))
        self.assertEqual(self.api.office_rankings(self.db), [dict(rank=34, symbol='BTCUSDT', status='HOLD')])
        for change in (
            "UPDATE robot_cycles SET data=json_set(data,'$.top50_day.bindings.34.sha','wrong')",
            "UPDATE robot_cycles SET data=json_set(data,'$.top50_day.snapshot.ranking[0][0]','XUSDT')",
            "UPDATE robot_cycles SET data=json_set(data,'$.top50_day.outcomes.34','TECHNICAL_NOEXEC')",
            "UPDATE robot_cycles SET data='{}'",
            "UPDATE robot_jobs SET state='PENDING'",
            "UPDATE research_browser_requests SET provider='OTHER'",
            "UPDATE research_browser_responses SET assistant_sha256='bad'",
            "UPDATE research_browser_responses SET output_sha256='bad'",
            "DELETE FROM research_browser_responses",
        ):
            with self.subTest(change=change):
                self.db.execute('SAVEPOINT original')
                self.db.execute(change)
                self.assertEqual(self.api.office_rankings(self.db), [])
                self.db.execute('ROLLBACK TO original')
                self.db.execute('RELEASE original')

    def day(self, day, symbols, records):
        at = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        market = dict(symbols=[dict(symbol=s, status='TRADING', contractType='PERPETUAL',
                                    quoteAsset='USDT') for s in symbols])
        ticks = [dict(symbol=s, quoteVolume=str(100-i), openTime=1, closeTime=2)
                 for i,s in enumerate(symbols)]
        snap = freeze_snapshot(at, market, ticks, checked_at=at)
        parts = [dict(bindings={}, outcomes={}) for _ in range(1 + max(r[0] for r in records)//3)]
        for epoch, rank, side in records:
            part = parts[epoch//3]
            symbol = symbols[rank-1]
            cycle = f'{day}:robot-v9:{epoch}'
            op = f'{cycle}:analysis-v9:{symbol}'
            part['bindings'][str(rank)] = dict(operation=op, symbol=symbol, rank=rank,
                                                day=day, cycle=cycle, sha=snap['sha'])
            part['outcomes'][str(rank)] = 'HOLD' if side=='HOLD' else 'SETUP_VALIDATED'
            body = json.dumps(dict(operation=op, context=dict(symbol=symbol)))
            raw = json.dumps(dict(symbol=symbol, side=side))
            stamp = at.timestamp() + epoch*100 + rank
            self.db.execute("INSERT INTO robot_jobs VALUES(?,?,'ANALYSIS',?,'COMPLETE','5')", (op,cycle,symbol))
            self.db.execute("INSERT INTO robot_candidates VALUES(?,?,?,?,NULL,NULL)",
                            (op,cycle,symbol,'HOLD' if side=='HOLD' else 'CLOSED'))
            self.db.execute("INSERT INTO api_requests VALUES(?,NULL,?,'COMPLETE',?,1,?,NULL)",
                            (op,digest(body),stamp,raw))
            self.db.execute("INSERT INTO research_browser_requests VALUES(?,'NEUROBRO_WEB','v',?,'m',?)",
                            (op,digest(body),body))
            self.db.execute("INSERT INTO research_browser_responses VALUES(?,'id',?,?,?,NULL,?,180)",
                            (op,digest(raw),raw,digest(raw),stamp+1))
        top = dict(mode='TOP50_V1', snapshot=snap, completed_rounds=parts[:-1], **parts[-1])
        self.db.execute("INSERT INTO robot_cycles VALUES(?,?,0,'ACTIVE',?)",
                        (day+':robot-v9:0',day,json.dumps(dict(top50_day=top))))

    def test_latest_distinct_before_sort_across_cycles_rounds_and_days(self):
        symbols = [f'S{n}USDT' for n in range(1,51)]
        self.day('2026-11-06', symbols, [(0,1,'SHORT'),(0,2,'LONG'),(0,46,'HOLD'),
                                         (1,48,'SHORT'),(1,50,'LONG'),(3,2,'HOLD')])
        # A new daily ranking puts S49 at rank 1. Earlier decisions retain their old ranks.
        self.day('2026-11-07', symbols[48:]+symbols[:48], [(0,1,'LONG')])
        self.db.execute('PRAGMA query_only=ON')
        self.assertEqual(self.api.office_rankings(self.db), [
            dict(rank=1, symbol='S49USDT', status='LONG'),
            dict(rank=2, symbol='S2USDT', status='HOLD'),
            dict(rank=46, symbol='S46USDT', status='HOLD'),
            dict(rank=48, symbol='S48USDT', status='SHORT'),
            dict(rank=50, symbol='S50USDT', status='LONG'),
        ])

    def test_only_inflight_work_activates_and_readers_never_write(self):
        from types import SimpleNamespace
        from threading import Lock
        from worker.fill_priority import FillPriority
        self.case.direct()
        FillPriority(self.db)
        self.db.execute("UPDATE robot_jobs SET state='PENDING'")
        self.db.execute("INSERT INTO order_intents VALUES('i',?,'BTCUSDT','POSITION_PROTECTED','{}')",
                        (native.OP,))
        self.db.execute("""INSERT INTO fill_priority(client_id,intent_id,order_id,symbol,payload,payload_sha256,
            cumulative_quantity,detected_at,state,claim) VALUES('c','i','o','BTCUSDT','{}','x','1',1,'RUNNING','proof')""")
        self.db.commit()
        controller = SimpleNamespace(lock=Lock(), busy=True, worker_failure=None)
        result = dict(robot=dict(robot_on=True,bot_status='VALIDATING'),research=dict(status='BUSY'))
        self.db.execute('PRAGMA query_only=ON')
        before = self.db.total_changes
        def read():
            value = self.api.office_live(self.db,controller,result)
            self.assertNotIn('_dialogue',value)
            self.assertFalse(self.db.in_transaction)
            return value['office_live']
        live = read()
        self.assertEqual(live['focus'],dict(symbol='BTCUSDT', rank=34))
        self.assertEqual([r['phase'] for r in live['tasks']], ['VALIDATE','PROTECT'])
        result['robot']['bot_status']='ANALYZING'
        for phase in ['COMPOSE','SEND','ANALYZE','REVIEW']:
            result['_dialogue']=(phase,'BTCUSDT')
            self.assertEqual([item['phase'] for item in read()['tasks']], [phase,'PROTECT'])
        self.assertEqual(self.db.total_changes,before)
        self.db.execute('PRAGMA query_only=OFF')
        self.db.execute("UPDATE fill_priority SET state='COMPLETE',claim=NULL")
        self.db.commit()
        result['robot']['bot_status']='POSITION_PROTECTED'
        self.assertEqual(read()['tasks'],[])
        self.assertEqual(read()['focus'],dict(symbol='BTCUSDT',rank=34))
        result['robot']['robot_on']=False
        self.assertIsNone(read()['focus'])

    def test_phase_comes_from_one_status_read_and_does_not_leak_fields(self):
        from types import SimpleNamespace
        from unittest.mock import patch, Mock
        import worker
        native={'provider':'NEUROBRO_WEB','status':'BUSY'}
        transport=Mock(return_value=dict(native,office_dialogue=dict(phase='REVIEW',symbol='BTCUSDT',prompt='private')))
        result={}
        with patch.object(worker,'neurobrowser_control',SimpleNamespace(helper_control=transport),create=True):
            self.api.session_status=lambda observe: observe('GET','/v1/status')
            self.assertEqual(self.api.office_research(result),native)
        transport.assert_called_once_with('GET','/v1/status')
        self.assertEqual(result,{'_dialogue':('REVIEW','BTCUSDT')})
