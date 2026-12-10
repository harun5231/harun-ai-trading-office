import copy, tempfile, types, unittest
from pathlib import Path
from unittest.mock import patch
from tests import test_analysis_continuation as m, test_analysis_response_recovery as rf
from worker.analysis_continuation import admit, record_return, active_grant
from worker.analysis_response_recovery import digest, sha, wire
from worker.core import Review
from agent import native_analysis_receipt as receipts

from worker import analysis_technical_terminal as target
from worker import analysis_technical_settlement as settle
from worker import analysis_unknown_expiry as expiry
from worker import analysis_unknown_settlement as legacy
NOW=m.NOW; OP=m.OP

class TechnicalTerminalTests(unittest.TestCase):
    def setUp(self):
        self.fx=m.AnalysisContinuationTests("test_original_clock_and_owner_risk_survive_explicit_followup_grant")
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp(); self.f=self.fx.f; self.db=self.fx.db
        self.source=self.fx.new_reply(repeat_prompt=True,approval=False,
            reply="Screenshot belum terbaca.\nCOIN: BTCUSDT\nARAH: HOLD")
        self.append(self.source,3,NOW+0.7)
        self.f.seal(self.source)
        from datetime import datetime, timezone
        from worker.futures_top50 import freeze_snapshot
        from worker import top50_screening as ranking
        at=datetime.fromtimestamp(NOW,timezone.utc)
        symbols=["BTCUSDT","HYPEUSDT"]+[f"TEST{i}USDT" for i in range(50)]
        self.catalog={sym:dict(symbol=sym,status="TRADING",contractType="PERPETUAL",quoteAsset="USDT") for sym in symbols}
        trades=[dict(symbol=sym,quoteVolume=str(500-i),openTime=int(NOW*1000)-86_400_000,closeTime=int(NOW*1000)-1)
                for i,sym in enumerate(symbols)]
        snap=freeze_snapshot(at,{"symbols":list(self.catalog.values())},trades,checked_at=at)
        self.binding=dict(cycle=m.CYCLE,operation=OP,symbol="BTCUSDT",day=m.DAY,rank=1,sha=snap["sha"])
        self.f.data["top50_rank"]=self.binding
        self.f.data["top50_day"]=dict(mode=ranking.MODE,snapshot=snap,next_idx=0,bindings={"1":self.binding},outcomes={})
        self.db.execute("UPDATE robot_cycles SET data=? WHERE id=?",(wire(self.f.data),m.CYCLE))
        self.grant=admit(self.fx.provider,self.source,now=NOW+3)
        record_return(self.fx.provider,self.grant,now=NOW+8)
        self.before=active_grant(self.db,OP)
        self.current=copy.deepcopy(self.source)
        for seq in range(4,8):
            self.append(self.current,seq,NOW+seq, correction=seq==4)
        proof=self.current["observation"]
        proof.update(observed_at=NOW+951,finished_at=NOW+952,session_observation={"reason":"CONNECTED"},
            room_initial_state="SENT",row_offset=98)
        proof["operation_scope"].update(initial_user=0,latest_user=14,
            reply_row=15,user_rows=list(range(0,16,2)))
        self.current["row_count"]=114
        proof["room_witness"]["journal_url_matches"]=True
        self.current.update(capture_sha256="b"*64, last_loaded_row_role="assistant",
            last_loaded_reply_complete=True,last_loaded_reply_sha256=sha(proof["rows"][-1]["text"]))
        prefix=digest({"operation":OP,"request_sha256":self.f.request_hash})[:16]
        self.current["capture_name"]="received-analysis-observation-"+prefix+"-"+"b"*64+".json"
        self.f.seal(self.current)
        self.base="analysis-continuation-"+self.grant["grant_id"]
        self.admitted=self.file(".admitted.json",dict(grant=self.grant,attempt=1,
            previous_not_sent_sha256=None,current_capture=self.current["capture_name"],admitted_at=NOW+3.1))
        self.sent=self.file(".send-attempted.json",dict(grant_id=self.grant["grant_id"],operation=OP,
            request_sha256=self.f.request_hash,attempted_at=NOW+4.05))
        self.challenge=NOW+953

    def append(self, envelope, seq, send, *, correction=False):
        proof=envelope["observation"]; rows=proof["rows"]; i=2*seq
        if i!=len(rows):raise AssertionError(i)
        previous=proof["receipt_files"][("native.intent.json" if seq==2 else "native."+str(seq-1)+".intent.json")]["value"]
        new=copy.deepcopy(previous); charts=new["followup_chart_evidence"]
        names=new["followup_attachment_names"]
        prompt=("Aku kirim chart terbaru setelah perbaikan UTC.\n"+self.f.payload["marker"] if correction else rows[-2]["text"])
        if seq in (5,6,7):prompt=proof["rows"][4]["text"]
        reason="Screenshot belum terbaca. Pernyataan terikat giliran %s.\nCOIN: BTCUSDT\nARAH: HOLD"%seq
        new.update(followup_sequence=seq,previous_followup_intent_sha256=digest(previous),
            initial_reply_sha256=sha(rows[-1]["text"]),initial_turns_sha256=digest(rows),followup_prompt_sha256=sha(prompt))
        check=new["material_send_check"]
        check.update(send_checked_at=send,data_age_at_send_check_seconds=send-check["data_observed_at"])
        proof["receipt_files"]["native."+str(seq)+".intent.json"]=dict(value=new,sha256=digest(new),bytes=len(wire(new,ascii=True).encode()))
        rows.extend([dict(role="user",text=prompt,attachments=names),dict(role="assistant",text=reason,complete=True,id="response-%s"%seq)])
        tile=copy.deepcopy(proof["file_tiles"][-1]);tile.update(row=i,prompt_sha256=sha(prompt))
        proof["file_tiles"].append(tile)
        proof["room_witness"]["followup_user_rows"]=list(range(2,len(rows),2))
        return envelope

    def file(self, suffix, value):
        raw=wire(value); return dict(name=self.base+suffix,sha256=sha(raw),bytes=len(raw.encode()),value=value)

    def evidence(self, envelope=None, *, stopped_at=NOW+7.5, readback=NOW+903.5, first_idle=NOW+904, recheck=NOW+952):
        envelope=envelope or self.current
        proof=envelope["observation"]
        bind=dict(schema_version=1,operation=OP,request_sha256=self.f.request_hash,
            grant_id=self.grant["grant_id"],attempt=1,reply_sha256=envelope["last_loaded_reply_sha256"],
            last_followup_sequence=7,receipt_files_sha256=digest(proof["receipt_files"]),terminal_reason=target.REASON)
        stop=self.file(".technical-stopped.json",dict(bind,kind=target.STOPPED_KIND,stopped_at=stopped_at,
            admission_sha256=self.admitted["sha256"],first_send_sha256=self.sent["sha256"]))
        seal=dict(bind,kind=target.KIND,source_observation_sha256=self.grant["source_observation_sha256"],
            **{k:envelope[k] for k in ("capture_name","capture_sha256","observation_sha256")},
            readback_at=readback,first_idle_at=first_idle,idle_rechecked_at=recheck,
            exclusive_actor_read=True,activity="IDLE_NO_PENDING_SEND",admission=self.admitted,first_send=self.sent,stopped=stop)
        return self.file("." + envelope["capture_sha256"] + ".technical-terminal.json",seal)

    def test_nominal_multi_pair_correction_then_repeats_does_not_write(self):
        count=self.db.total_changes
        result=target.validate_technical_terminal(self.fx.provider,self.current,self.evidence(),now=self.challenge)
        self.assertEqual((result["first_followup"],result["last_followup"]),(4,7))
        self.assertEqual(result["provider_delivery_outcome"],"UNKNOWN")
        self.assertEqual(active_grant(self.db,OP),self.before)
        self.assertEqual(self.db.total_changes,count)
        self.assertIsNone(self.db.execute("SELECT 1 FROM research_browser_responses").fetchone())
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM order_intents WHERE candidate_id=?",(OP,)).fetchone()[0],0)

    def test_report_sources_must_be_fresh_scoped_exact_and_materialized(self):
        failures=[
          lambda p:p["operation_scope"].update(verified=False),
          lambda p:p.update(row_offset=99),
          lambda p:p["rows"][9].update(text="forged prior"),
          lambda p:p["rows"][1].update(id="display-rerender"),
          lambda p:p["file_tiles"][-1]["file_tile_witnesses"][0]["witness"][3].update(ready=False),
          lambda p:p["rows"][-1].update(text="COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nSL: 98\nTP: 104"),
          lambda p:p["rows"][10].update(attachments=["wrong"]),
        ]
        for mutate in failures:
            bad=copy.deepcopy(self.current); proof=bad["observation"]
            mutate(proof);bad["last_loaded_reply_sha256"]=sha(proof["rows"][-1]["text"]);self.f.seal(bad)
            with self.subTest(mutate=mutate),self.assertRaises(Review):
                target.validate_technical_terminal(self.fx.provider,bad,self.evidence(bad),now=self.challenge)
        with self.assertRaises(Review):
            target.validate_technical_terminal(self.fx.provider,self.current,self.evidence(),now=self.challenge+121)

    def test_idle_and_stopped_are_not_inferred_from_age(self):
        for evidence in [self.evidence(stopped_at=NOW+1), self.evidence(readback=NOW+902),
                         self.evidence(first_idle=NOW+950)]:
            with self.assertRaises(Review):
                target.validate_technical_terminal(self.fx.provider,self.current,evidence,now=self.challenge)
        forged=self.evidence();forged["value"]["stopped"]["value"]["reply_sha256"]="0"*64
        forged=self.file("." + self.current["capture_sha256"] + ".technical-terminal.json",forged["value"])
        with self.assertRaises(Review):
            target.validate_technical_terminal(self.fx.provider,self.current,forged,now=self.challenge)

    def test_audit_and_preimage_are_required(self):
        marker=self.evidence()
        self.db.execute("UPDATE analysis_continuation_returns SET state='RETURNED' WHERE grant_id=?",(self.grant["grant_id"],))
        with self.assertRaises(Review):
            target.validate_technical_terminal(self.fx.provider,self.current,marker,now=self.challenge)
        self.db.execute("UPDATE analysis_continuation_returns SET state='UNKNOWN' WHERE grant_id=?",(self.grant["grant_id"],))
        self.db.execute("INSERT INTO order_intents VALUES(?,?,?,?,?)",(OP,OP,"BTCUSDT","SUBMITTED","accepted"))
        with self.assertRaises(Review):
            target.validate_technical_terminal(self.fx.provider,self.current,marker,now=self.challenge)

    def test_atomic_restart_late_callbacks_and_rank_consumes_once(self):
        risk=tuple(self.db.execute("SELECT enabled,risk FROM robot_settings").fetchone())
        e=self.evidence()
        answer=settle.settle_technical_terminal(self.fx.provider,self.current,e,now=self.challenge,permitted=lambda:True)
        restarted=object.__new__(self.fx.native.NeuroBrowser); restarted.db=self.db
        restarted.chart_max_age=self.fx.provider.chart_max_age
        self.assertEqual(settle.settle_technical_terminal(restarted,self.current,e,now=self.challenge+10000,
            permitted=lambda:True),answer)
        self.assertEqual(settle.technical_terminal_outcome(restarted,self.binding),settle.OUTCOME)
        self.assertIsNone(active_grant(self.db,OP))
        from worker.neuroapi import SETUP_SCHEMA_V4
        late=dict(operation=OP,marker=self.f.payload["marker"],request_sha256=self.f.request_hash,
            response_id="late-long",assistant_text='COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nTP: 104\nSL: 98',
            output=dict(symbol="BTCUSDT",side="LONG",limit_entry=100,take_profit=104,stop_loss=98,risk_reward=2),
            chart_evidence=self.current["observation"]["receipt_files"]["native.7.intent.json"]["value"]["followup_chart_evidence"])
        with self.assertRaises(Review):
            restarted._record_browser_response(OP,self.f.body,self.f.request_hash,late,SETUP_SCHEMA_V4,
                self.f.forbid,self.f.context,received_at=self.challenge+1,recovery=True)
        with self.assertRaises(Review):
            record_return(restarted,self.grant,dict(kind="NATIVE_ANALYSIS_CONTINUATION_RESULT_V1"),now=self.challenge+1)
        from worker import top50_screening as ranking
        from datetime import datetime,timezone
        from unittest.mock import Mock
        at=datetime.fromtimestamp(NOW,timezone.utc)
        co_module,co=self.f.coordinator()
        co.store.event=Mock(); co.store.entries=lambda day:0
        co.screen=self.f.forbid; co.neuro.ask=self.f.forbid
        co.neuro.observe_received_analysis=self.f.forbid
        co.analyze=Mock(return_value={"bot_status":"ANALYZING"})
        co.neuro=restarted
        with patch.object(ranking,"instant",return_value=at):
            self.assertEqual(ranking.step(co,m.DAY,{},2)["wait_reason"],"TOP50_RANK_COMPLETE")
            self.assertIsNone(settle.technical_terminal_outcome(restarted,self.binding))
            self.assertEqual(ranking.step(co,m.DAY,{},2)["bot_status"],"ANALYZING")
        self.assertEqual(co.analyze.call_args.args[2],"HYPEUSDT")
        top=__import__('json').loads(self.f.row("robot_cycles")["data"])["top50_day"]
        self.assertEqual((top["next_idx"],top["outcomes"]),(1,{"1":"TECHNICAL_NOEXEC"}))
        self.assertEqual(tuple(self.db.execute("SELECT enabled,risk FROM robot_settings").fetchone()),risk)
        self.assertIsNone(self.db.execute("SELECT 1 FROM research_browser_responses").fetchone())
        self.assertEqual(self.db.execute("SELECT count(*) FROM order_intents WHERE candidate_id=?",(OP,)).fetchone()[0],0)
        self.assertEqual(tuple(self.db.execute("SELECT state,response FROM analysis_continuation_returns").fetchone()),("UNKNOWN",None))
        self.assertIsNone(self.f.row("api_requests")["output"])

    def test_transaction_rollback_on_gate_change_and_retry(self):
        row=self.f.row
        pre=[row(name) for name in ("api_requests","robot_jobs","robot_candidates")]
        will=iter((True,True,False))
        with self.assertRaises(Review):
            settle.settle_technical_terminal(self.fx.provider,self.current,self.evidence(),now=self.challenge,permitted=lambda:next(will))
        self.assertFalse(self.db.in_transaction)
        self.assertIsNone(settle._journal(self.db,OP))
        self.assertEqual([row(name) for name in ("api_requests","robot_jobs","robot_candidates")],pre)
        self.assertEqual(active_grant(self.db,OP),self.before)
        settle.settle_technical_terminal(self.fx.provider,self.current,self.evidence(),now=self.challenge,permitted=lambda:True)
        self.assertEqual(settle.technical_terminal_outcome(self.fx.provider,self.binding),settle.OUTCOME)

    def test_newer_job_inserted_between_validation_and_cas_rolls_back(self):
        calls=0
        def permit():
            nonlocal calls
            calls+=1
            if calls==2:
                self.db.execute("INSERT INTO robot_jobs VALUES(?,?,?,?,?,?)",
                    (m.CYCLE+":analysis-v9:HYPEUSDT",m.CYCLE,"ANALYSIS","HYPEUSDT","PENDING","5"))
            return True
        with self.assertRaises(Review):
            settle.settle_technical_terminal(self.fx.provider,self.current,self.evidence(),now=self.challenge,permitted=permit)
        self.assertIsNone(settle._journal(self.db,OP))
        self.assertEqual(active_grant(self.db,OP),self.before)
        self.assertEqual(self.db.execute("SELECT count(*) FROM robot_jobs").fetchone()[0],1)

    def test_durable_readback_rejects_corruption_and_foreign_binding(self):
        settle.settle_technical_terminal(self.fx.provider,self.current,self.evidence(),now=self.challenge,permitted=lambda:True)
        with self.assertRaises(Review):
            settle.technical_terminal_outcome(self.fx.provider,dict(self.binding,sha="f"*64))
        journal=settle._journal(self.db,OP)
        proof=__import__('json').loads(journal["proof"])
        proof["terminal_entry"]["value"]["stopped"]["value"]["reply_sha256"]="f"*64
        raw=wire(proof)
        self.db.execute("UPDATE analysis_response_recoveries SET proof=?,proof_sha256=? WHERE operation=?",(raw,sha(raw),OP))
        with self.assertRaises(Review):
            settle.technical_terminal_outcome(self.fx.provider,self.binding)

    def legacy_idle(self, *, unscoped=False):
        self.challenge=NOW+999
        proof=self.current["observation"]
        proof.update(observed_at=NOW+994,finished_at=NOW+998)
        if unscoped:
            proof["operation_scope"].update(verified=False,unmatched_intents=["native.4.intent.json"])
            proof["file_tiles"]=[]
        self.f.seal(self.current)
        actor="a"*64
        sample=dict(kind=expiry.KIND,operation=OP,request_sha256=self.f.request_hash,
            grant_id=self.grant["grant_id"],source_observation_sha256=self.grant["source_observation_sha256"],
            actor_epoch=actor,room=proof["room"],initial_prompt_sha256=sha(proof["rows"][0]["text"]),
            room_prompt_matches=1,visible_tail_sha256=digest(proof["rows"]),receipt_files_sha256=digest(proof["receipt_files"]),
            latest_capture_sha256=self.current["capture_sha256"],observed_at=NOW+997,
            positive_idle_reads=4,queued_requests=0,actor_claim_exclusive=True,
            canonical_new_response=False,browser_send_active=False)
        return actor,dict(sample,latest_capture_sha256="3"*64,observed_at=NOW+949),sample

    def test_legacy_expiry_is_atomic_durable_without_a_forged_stopped_marker(self):
        actor,first,last=self.legacy_idle(unscoped=True)
        doc=legacy.settle_unknown_expiry(self.fx.provider,self.current,first,last,now=self.challenge,actor_epoch=actor,
            permitted=lambda:True)
        self.assertEqual(doc["provider_delivery_outcome"],"UNKNOWN")
        self.assertFalse(doc["rank_write_authorized"])
        restarted=object.__new__(self.fx.native.NeuroBrowser); restarted.db=self.db
        restarted.chart_max_age=self.fx.provider.chart_max_age
        self.assertEqual(legacy.unknown_expiry_outcome(restarted,self.binding),"UNKNOWN_NOEXEC")
        self.assertEqual(legacy.settle_unknown_expiry(restarted,self.current,first,last,now=self.challenge+50000,
            actor_epoch=actor,permitted=lambda:True),doc)
        self.assertEqual(tuple(self.db.execute("SELECT state,response FROM analysis_continuation_returns").fetchone()),("UNKNOWN",None))
        self.assertIsNone(self.db.execute("SELECT 1 FROM research_browser_responses").fetchone())
        self.assertIsNone(active_grant(self.db,OP))
        with self.assertRaises(Review):
            record_return(restarted,self.grant,dict(kind="NATIVE_ANALYSIS_CONTINUATION_RESULT_V1"),now=self.challenge+1)
        from worker.neuroapi import SETUP_SCHEMA_V4
        late=dict(operation=OP,marker=self.f.payload["marker"],request_sha256=self.f.request_hash,
            response_id="late-long",assistant_text='COIN: BTCUSDT\nARAH: LONG\nENTRY: 100\nTP: 104\nSL: 98',
            output=dict(symbol="BTCUSDT",side="LONG",limit_entry=100,take_profit=104,stop_loss=98,risk_reward=2),
            chart_evidence=self.current["observation"]["receipt_files"]["native.7.intent.json"]["value"]["followup_chart_evidence"])
        with self.assertRaises(Review):
            restarted._record_browser_response(OP,self.f.body,self.f.request_hash,late,SETUP_SCHEMA_V4,
                self.f.forbid,self.f.context,received_at=self.challenge+1,recovery=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM order_intents WHERE candidate_id=?",(OP,)).fetchone()[0],0)
        self.assertIsNone(self.f.row("api_requests")["output"])

    def test_legacy_rejects_other_actor_pending_or_insufficient_idle(self):
        actor,first,last=self.legacy_idle(unscoped=True)
        for old,new in ((dict(first,actor_epoch="b"*64),last),(first,dict(last,queued_requests=1)),
                        (dict(first,observed_at=NOW+960),last),(first,dict(last,visible_tail_sha256="4"*64)),
                        (first,dict(last,canonical_new_response=True)),(dict(first,actor_claim_exclusive=False),last)):
            with self.subTest(old=old,new=new),self.assertRaises(Review):
                legacy.settle_unknown_expiry(self.fx.provider,self.current,old,new,now=self.challenge,
                    actor_epoch=actor,permitted=lambda:True)
        self.assertEqual(active_grant(self.db,OP),self.before)

    def test_legacy_cursor_consumes_settlement_once_then_queues_next(self):
        actor,first,last=self.legacy_idle(unscoped=True)
        legacy.settle_unknown_expiry(self.fx.provider,self.current,first,last,now=self.challenge,
            actor_epoch=actor,permitted=lambda:True)
        from worker import top50_screening as ranking
        from datetime import datetime,timezone
        from unittest.mock import Mock
        at=datetime.fromtimestamp(NOW,timezone.utc)
        _,co=self.f.coordinator()
        co.store.event=Mock(); co.store.entries=lambda day:0
        co.screen=self.f.forbid; co.neuro.ask=self.f.forbid
        co.neuro.observe_received_analysis=self.f.forbid
        co.analyze=Mock(return_value={"bot_status":"ANALYZING"})
        co.neuro=self.fx.provider
        with patch.object(ranking,"instant",return_value=at):
            self.assertEqual(ranking.step(co,m.DAY,{},2)["wait_reason"],"TOP50_RANK_COMPLETE")
            self.assertIsNone(legacy.unknown_expiry_outcome(self.fx.provider,self.binding))
            self.assertEqual(ranking.step(co,m.DAY,{},2)["bot_status"],"ANALYZING")
        self.assertEqual(co.analyze.call_args.args[2],"HYPEUSDT")
        top=__import__('json').loads(self.f.row("robot_cycles")["data"])["top50_day"]
        self.assertEqual((top["next_idx"],top["outcomes"]),(1,{"1":"UNKNOWN_NOEXEC"}))

    def test_legacy_never_discards_a_real_positive_stock_reply(self):
        last=self.current["observation"]["rows"][-1]
        last["text"]='{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}'
        self.current["last_loaded_reply_sha256"]=sha(last["text"])
        actor,first,last=self.legacy_idle(unscoped=False)
        from worker.analysis_response_recovery import validate_observation
        result,_,_=validate_observation(self.fx.provider,self.current,self.f.payload,self.f.created,now=self.challenge)
        self.assertEqual(result["output"]["side"],"HOLD")
        with self.assertRaises(Review):
            legacy.settle_unknown_expiry(self.fx.provider,self.current,first,last,now=self.challenge,
                actor_epoch=actor,permitted=lambda:True)

    def test_legacy_rollback_after_permission_change_and_no_external_writer(self):
        actor,first,last=self.legacy_idle(unscoped=True)
        flags=iter((True,True,False))
        with self.assertRaises(Review):
            legacy.settle_unknown_expiry(self.fx.provider,self.current,first,last,now=self.challenge,
                actor_epoch=actor,permitted=lambda:next(flags))
        self.assertEqual(active_grant(self.db,OP),self.before)
        self.assertIsNone(settle._journal(self.db,OP))
        self.assertFalse(self.db.in_transaction)

    def test_legacy_native_producer_and_worker_agree_on_full_idle_suffix(self):
        self.exercise_native_idle_expiry()

    def test_complete_unattributed_market_hold_expires_only_after_wib_rollover(self):
        self.exercise_native_idle_expiry(complete_reply=(
            'Keempat lampiran sudah terbaca. Candle 15M belum tertutup.\nKeputusan: HOLD.\n'
            '{"COIN":"BTCUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}'))

    def exercise_native_idle_expiry(self, complete_reply=None):
        import queue, threading
        from agent import native_legacy_unknown as native
        from unittest.mock import Mock
        proof=copy.deepcopy(self.current["observation"])
        proof["operation_scope"].update(verified=False,unmatched_intents=["native.4.intent.json"],
            reply_complete=True,reason="OPERATION_TRANSCRIPT_UNVERIFIED")
        now=NOW
        if complete_reply is not None:
            proof["rows"][-1]["text"]=complete_reply
            now+=86400
        proof["room_witness"]["initial_analysis_user_rows"]=[0]
        proof["room_witness"]["same_loaded_room_verified"]=True
        proof["history_restored"]=False
        proof["manual_context_receipts"]=[]
        actor=types.SimpleNamespace(thread=threading.current_thread(),claim=threading.Lock(),
            stopping=threading.Event(), _mode=lambda:"AUTOMATION",
            sessions=types.SimpleNamespace(active=lambda:False),queue=queue.Queue())
        room=types.SimpleNamespace(store=types.SimpleNamespace(root="/fixture"),full_turns=lambda:copy.deepcopy(proof["rows"]))
        raw=types.SimpleNamespace(page=Mock(),status=lambda **kwargs:"CONNECTED")
        raw.page.url=proof["room"]["url"]
        captures={}
        def capture(at,sha_value):
            proof.update(observed_at=at-1,finished_at=at+1)
            envelope=copy.deepcopy(self.current)
            key=target.digest(dict(operation=OP,request_sha256=self.f.request_hash))[:16]
            envelope.update(capture_name="received-analysis-observation-"+key+"-"+sha_value+".json",
                capture_sha256=sha_value,row_count=len(proof["rows"]),
                last_loaded_reply_sha256=sha(proof["rows"][-1]["text"]))
            envelope["observation"]=native._project_operation(proof)
            self.f.seal(envelope)
            return envelope
        selected=self.admitted,self.sent
        self.assertIn(self.grant["next_followup_sequence"],range(1,8))
        with actor.claim,patch.object(native,"_one_native_attempt",return_value=selected),\
             patch.object(native,"_empty_owned_composer",return_value=True),\
             patch("agent.native_analysis_terminal._read_json",side_effect=lambda root,name:captures.get(name)),\
             patch("agent.native_turn_batch._write",side_effect=lambda root,name,val:captures.setdefault(name,val)):
            if complete_reply is not None:
                capture(NOW+951,"7"*64)
                with patch.object(native.time,"time",return_value=NOW+951):
                    self.assertIsNone(native.idle_candidate(actor,room,raw,proof,self.f.payload))
                capture(now+951,"7"*64)
                with patch.object(native.time,"time",return_value=now+951), \
                     patch.dict(proof["operation_scope"],verified=True):
                    self.assertIsNone(native.idle_candidate(actor,room,raw,proof,self.f.payload))
                with patch.object(native.time,"time",return_value=now+951), \
                     patch.dict(proof["operation_scope"],reason="OPERATION_MARKER_UNVERIFIED"):
                    self.assertIsNone(native.idle_candidate(actor,room,raw,proof,self.f.payload))
                rejects=(complete_reply.replace('BTCUSDT','ETHUSDT'),
                         complete_reply.replace('Keputusan: HOLD.','Keputusan: LONG.').replace(
                             '"ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null',
                             '"ARAH":"LONG","ENTRY":"10","TP":"14","SL":"8"'),
                         'Keempat lampiran sudah terbaca. Candle 15M belum tertutup.',
                         complete_reply.replace('Keputusan: HOLD.','Jika harga tetap di bawah 10, HOLD.'))
                for reply in rejects:
                    with patch.object(native.time,"time",return_value=now+951), \
                         patch.dict(proof["rows"][-1],text=reply):
                        self.assertIsNone(native.idle_candidate(actor,room,raw,proof,self.f.payload))
            e=capture(now+951,"8"*64)
            with patch.object(native.time,"time",return_value=now+951):
                self.assertIsNone(native.retain_idle_pair(actor,room.store.root,
                    native.idle_candidate(actor,room,raw,proof,self.f.payload),e))
            e=capture(now+997,"9"*64)
            with patch.object(native.time,"time",return_value=now+997):
                custody=native.idle_candidate(actor,room,raw,proof,self.f.payload)
                self.assertIsNotNone(custody)
                pair=native.retain_idle_pair(actor,room.store.root,custody,e)
            actor.queue.put("unrelated actor work")
            self.assertIsNone(native.idle_candidate(actor,room,raw,proof,self.f.payload))
        self.assertIsNotNone(pair)
        report=legacy.settle_unknown_expiry(self.fx.provider,e,pair["first"],pair["latest"],
            now=now+999,actor_epoch=pair["actor_epoch"],permitted=lambda:True)
        self.assertEqual(report["provider_delivery_outcome"],"UNKNOWN")
        self.assertIsNone(self.db.execute("SELECT 1 FROM order_intents WHERE candidate_id=?",(OP,)).fetchone())
