"""Detached rank 42 checks for a *separately eligible* native NOEXEC."""
from datetime import datetime, timezone
import copy
import json
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from worker import top50_screening as ranking
from worker.analysis_response_recovery import (
    KIND, UNKNOWN_TERMINAL, _retire_unknown_analysis, received_nonexecuted, sha, wire,
)
from worker.core import Review
from worker.futures_top50 import freeze_snapshot
from worker.neuroapi import SETUP_SCHEMA_V4
from tests import test_analysis_response_recovery as native


SYMBOL = 'BLESSUSDT'
DAY = '2026-12-08'
CYCLE = DAY + ':robot-v9:0'
OP = CYCLE + ':analysis-v9:' + SYMBOL
AT = datetime(2026, 12, 7, 19, 34, tzinfo=timezone.utc)
NOW = AT.timestamp()
AFTER = NOW+1011


def offline_no_io(*args, **kwargs):
    raise AssertionError('Must not send provider messages, upload, call the model, or order')


class Rank42UnknownNoexec(unittest.TestCase):
    def setUp(self):
        globals_patch = patch.multiple(native, NOW=NOW, DAY=DAY, CYCLE=CYCLE, OP=OP)
        globals_patch.start()
        self.addCleanup(globals_patch.stop)
        self.fixture = native.AnalysisResponseRecoveryTests()
        self.addCleanup(self.fixture.doCleanups)
        make_context = native.native_context_200
        with patch.object(native, 'native_context_200',
                side_effect=lambda *args: json.loads(json.dumps(make_context(*args)).replace('BTCUSDT', SYMBOL))), \
             patch.object(native.tempfile, 'TemporaryDirectory',
                return_value=SimpleNamespace(name='/not-written', cleanup=lambda:None)), \
             patch.object(native.Path, 'chmod', side_effect=lambda mode:None), \
             patch.object(self.fixture, 'fixture',
                side_effect=lambda: native.AnalysisResponseRecoveryTests.fixture(self.fixture, approval=False, symbol=SYMBOL)):
            self.fixture.setUp()
        self.db = self.fixture.db
        self.db.execute('UPDATE robot_jobs SET symbol=? WHERE operation=?',(SYMBOL,OP))
        self.db.execute('UPDATE robot_candidates SET symbol=? WHERE id=?',(SYMBOL,OP))
        symbols=[f'TEST{i}USDT' for i in range(41)]+[SYMBOL]+[f'TEST{i}USDT' for i in range(42,54)]
        catalog=[dict(symbol=s,status='TRADING',contractType='PERPETUAL',quoteAsset='USDT') for s in symbols]
        prices=[dict(symbol=s,quoteVolume=str(500-i),openTime=int(NOW*1000)-86400000,closeTime=int(NOW*1000)-1) for i,s in enumerate(symbols)]
        snap=freeze_snapshot(AT,{'symbols':catalog},prices,checked_at=AT)
        self.assertEqual(snap['ranking'][41][0],SYMBOL)
        binding=dict(operation=OP,cycle=CYCLE,symbol=SYMBOL,rank=42,day=DAY,sha=snap['sha'])
        self.data=dict(target=2,screen=-1,replacements=0,queue=[],seen=[SYMBOL],
            round_symbols=[SYMBOL],top50_rank=binding,top50_day=dict(mode=ranking.MODE,snapshot=snap,
            next_idx=41,bindings={'42':binding},outcomes={str(i):'HOLD' for i in range(1,42)}))
        self.put_data()
        self.fixture.provider.transport = offline_no_io

    def put_data(self):
        self.db.execute('UPDATE robot_cycles SET data=? WHERE id=?',(json.dumps(self.data),CYCLE))

    def coordinator(self, db, analyzed=None):
        def save(cycle,data,state='ACTIVE'):
            if db.execute('UPDATE robot_cycles SET state=?,data=? WHERE id=?',
                          (state,json.dumps(data),cycle)).rowcount!=1:
                raise AssertionError('Unknown cycle')
        def analyze(cycle,data,symbol,account,today):
            if analyzed is None:
                return offline_no_io()
            analyzed.append((cycle,symbol,today))
            return dict(bot_status='ANALYZING')
        return SimpleNamespace(db=db, allowed=lambda today:True, save_cycle=save,
            exposed_symbols=lambda account:set(), analyze=analyze,
            store=SimpleNamespace(entries=lambda today:0,report=lambda status,account=None,**kw:dict(bot_status=status,**kw)))

    def progress(self, db):
        return json.loads(db.execute('SELECT data FROM robot_cycles WHERE id=?',(CYCLE,)).fetchone()[0])['top50_day']

    def retire_with_native_proof(self):
        # Synthetic positive native no-message history with preexisting tests.
        # It does NOT claim the real posted BLESS chain meets these conditions.
        envelope=self.fixture.missing_prompt()
        _retire_unknown_analysis(self.fixture.provider,envelope,now=AFTER)
        self.assertTrue(received_nonexecuted(self.db,self.fixture.row('robot_candidates')))
        return envelope

    def test_verified_noexec_advances_rank_once_across_restart_and_fences_late_long(self):
        self.retire_with_native_proof()
        with patch.object(ranking,'instant',return_value=datetime.fromtimestamp(AFTER,timezone.utc)):
            self.assertEqual(ranking.step(self.coordinator(self.db),DAY,{},2)['wait_reason'],'TOP50_RANK_COMPLETE')
            p=self.progress(self.db)
            self.assertEqual(p['next_idx'],42)
            self.assertEqual(p['outcomes']['42'],'UNKNOWN_NOEXEC')
            self.assertIsNone(self.fixture.row('api_requests')['output'])
            restored=sqlite3.connect(':memory:',isolation_level=None)
            self.addCleanup(restored.close)
            restored.row_factory=sqlite3.Row
            self.db.backup(restored)
            touched=[]
            self.assertEqual(ranking.step(self.coordinator(restored,touched),DAY,{},2)['bot_status'],'ANALYZING')
            self.assertEqual(touched,[(CYCLE,'TEST42USDT',DAY)])
            self.assertEqual(self.progress(restored)['next_idx'],42)
        p=object.__new__(type(self.fixture.provider));p.db=restored
        p.chart_max_age=180;p.transport=offline_no_io
        reply=dict(operation=OP, marker=self.fixture.body['marker'],
            request_sha256=self.fixture.request_hash, response_id='late-id',
            output=dict(symbol=SYMBOL,side='LONG',limit_entry=100,stop_loss=99,take_profit=102,risk_reward=2),
            assistant_text='COIN: '+SYMBOL+'\nARAH: LONG\nENTRY: 100\nSL: 99\nTP: 102',chart_evidence=[])
        with self.assertRaisesRegex(Review,'LOCAL_PROCESSING_FAILED'):
            p._record_browser_response(OP,self.fixture.body,self.fixture.request_hash,reply,SETUP_SCHEMA_V4,
                offline_no_io,self.fixture.context,received_at=AFTER+50,recovery=True)
        self.assertEqual(restored.execute('SELECT state,output FROM api_requests WHERE operation=?',(OP,)).fetchone()[:],
                         (UNKNOWN_TERMINAL,None))
        self.assertIsNone(restored.execute('SELECT 1 FROM research_browser_responses WHERE operation=?',(OP,)).fetchone())
        self.assertIsNone(restored.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(OP,)).fetchone())

    def assert_blocked(self):
        with self.assertRaisesRegex(Review,'TOP50_NOEXEC_PROOF_UNVERIFIED'):
            ranking.step(self.coordinator(self.db),DAY,{},2)
        p=self.progress(self.db)
        self.assertEqual(p['next_idx'],41)
        self.assertNotIn('42',p['outcomes'])
        self.assertIsNone(self.db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(OP,)).fetchone())

    def test_forged_terminal_without_durable_proof_is_blocked(self):
        self.db.execute('UPDATE api_requests SET state=? WHERE operation=?',(UNKNOWN_TERMINAL,OP))
        self.db.execute("UPDATE robot_jobs SET state='REQUEST_REJECTED' WHERE operation=?",(OP,))
        self.db.execute('UPDATE robot_candidates SET failure_code=? WHERE id=?',(UNKNOWN_TERMINAL,OP))
        self.assert_blocked()

    def test_reconciled_proof_tampering_or_request_hash_change_blocks(self):
        self.retire_with_native_proof()
        row=self.db.execute('SELECT proof,proof_sha256 FROM analysis_response_recoveries').fetchone()
        proof,proof_sha=row
        self.db.execute('UPDATE analysis_response_recoveries SET proof_sha256=?',('1'*64,))
        self.assert_blocked()
        self.db.execute('UPDATE analysis_response_recoveries SET proof_sha256=?',(proof_sha,))
        bad=json.loads(proof);bad['observation']['status']='CONNECTED_TAMPERED';bad=wire(bad)
        self.db.execute('UPDATE analysis_response_recoveries SET proof=?,proof_sha256=?',(bad,sha(bad)))
        self.assert_blocked()
        self.db.execute('UPDATE analysis_response_recoveries SET proof=?,proof_sha256=?',(proof,proof_sha))
        self.db.execute('UPDATE api_requests SET body_hash=? WHERE operation=?',('2'*64,OP))
        self.assert_blocked()

    def test_observed_bless_shape_is_not_eligible_for_existing_retirement(self):
        envelope=self.fixture.missing_prompt()
        self.data.update(queue=[SYMBOL],seen=[],round_symbols=[])
        self.put_data()
        self.db.execute("UPDATE api_requests SET state='PENDING' WHERE operation=?",(OP,))
        self.db.execute("UPDATE robot_jobs SET state='PENDING' WHERE operation=?",(OP,))
        self.db.execute("UPDATE robot_cycles SET state='ACTIVE' WHERE id=?",(CYCLE,))
        # Even a valid old absence fixture cannot authorize #2143 live shape,
        # and actual #2143 additionally disproves absence.
        with self.assertRaises(Review):
            _retire_unknown_analysis(self.fixture.provider,envelope,now=AFTER)
        self.assertEqual(self.progress(self.db)['next_idx'],41)
        self.assertIsNone(self.db.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(OP,)).fetchone())

class UnknownContinuationTerminalReply(unittest.TestCase):
    def test_exact_technical_reply_and_late_long_cannot_turn_unknown_into_a_trade(self):
        # The authored technical body and a later attempted LONG are not the
        # authenticated native terminal proof required by rank 42. Reopen the
        # SQLite file, not just a Python provider object, before the late return.
        import os
        from pathlib import Path
        import tempfile
        from tests.test_analysis_continuation import AnalysisContinuationTests
        from worker.analysis_continuation import (admit, active_grant, record_return,
             restore_received_checkpoint, verify_dispatch_grant, _bound_hold_turn)
        from worker.analysis_response_recovery import validate_observation, recover_received_analysis
        from tests import test_analysis_continuation as continuation_fixture
        operation=continuation_fixture.OP
        current=continuation_fixture.NOW
        case=AnalysisContinuationTests('test_original_clock_and_owner_risk_survive_explicit_followup_grant')
        case.setUp()
        self.addCleanup(case.doCleanups)
        original=case.f
        grant=admit(case.provider,case.envelope,now=current)
        record_return(case.provider,grant,now=current+1)
        retained=active_grant(case.db,operation)
        observed=case.new_reply(repeat_prompt=True,approval=False,reply=(
            'Screenshot belum terbaca. Tidak ada keputusan pasar.\n'
            '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}'))
        obs=observed['observation']
        self.assertEqual(obs['rows'][-4]['text'],obs['rows'][-2]['text'])
        self.assertTrue(_bound_hold_turn(case.provider,retained,grant,obs,retained['updated']))
        self.assertEqual(validate_observation(case.provider,observed,original.payload,
            original.created,now=current+5,repair=True)['reason'],'NEUROBRO_INPUT_UNREADABLE')
        with self.assertRaisesRegex(Review,'ANALYSIS_CONTINUATION_OUTCOME_UNKNOWN'):
            restore_received_checkpoint(case.provider,observed,now=current+5)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'ledger.sqlite3'
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            os.close(fd)
            writer=sqlite3.connect(path,isolation_level=None)
            try: case.db.backup(writer)
            finally: writer.close()
            reloaded=sqlite3.connect(path,isolation_level=None)
            try:
                reloaded.row_factory=sqlite3.Row
                provider=object.__new__(type(case.provider))
                provider.db=reloaded
                provider.chart_max_age=case.provider.chart_max_age
                recovered_at=current+901
                obs.update(observed_at=recovered_at-2,finished_at=recovered_at-1)
                original.seal(observed)
                self.assertFalse(verify_dispatch_grant(reloaded,operation,original.request_hash,
                    obs['room']['day'],recovered_at))
                with self.assertRaisesRegex(Review,'ANALYSIS_CONTINUATION_OUTCOME_UNKNOWN'):
                    restore_received_checkpoint(provider,observed,now=recovered_at)
                with self.assertRaisesRegex(Review,'NEUROBRO_INPUT_UNREADABLE'):
                    recover_received_analysis(provider,observed,now=recovered_at)
                late=dict(kind='NATIVE_ANALYSIS_CONTINUATION_RESULT_V1',operation=operation,
                    request_sha256=original.request_hash,grant_id=grant['grant_id'],
                    result=dict(output=dict(symbol='BTCUSDT',side='LONG',limit_entry=100,
                        stop_loss=99,take_profit=102,risk_reward=2)))
                with self.assertRaises(Review):
                    record_return(provider,grant,late,now=recovered_at+1)
                self.assertEqual(active_grant(reloaded,operation),retained)
                self.assertEqual(tuple(reloaded.execute(
                    'SELECT state,response FROM analysis_continuation_returns WHERE grant_id=?',
                    (grant['grant_id'],)).fetchone()),('UNKNOWN',None))
                self.assertIsNone(reloaded.execute('SELECT output FROM api_requests WHERE operation=?',(operation,)).fetchone()[0])
                self.assertIsNone(reloaded.execute('SELECT 1 FROM research_browser_responses WHERE operation=?',(operation,)).fetchone())
                self.assertIsNone(reloaded.execute('SELECT 1 FROM order_intents WHERE candidate_id=?',(operation,)).fetchone())
            finally:
                reloaded.close()
