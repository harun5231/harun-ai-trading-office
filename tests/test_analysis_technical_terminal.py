import copy, types, unittest
import hashlib, json, threading
from unittest.mock import patch
from tests import test_analysis_continuation as m, test_analysis_response_recovery as rf
from worker.analysis_continuation import admit, record_return, active_grant
from worker.analysis_response_recovery import digest, sha, wire
from worker.core import Review
from worker import analysis_technical_terminal as target
from agent import native_analysis_technical as producer
from agent import native_analysis_receipt as receipts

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

def browser_and_worker_agree(self):
    n=producer
    proof=self.current['observation']
    admission,send=self.admitted,self.sent
    actor=types.SimpleNamespace(thread=threading.current_thread(),claim=threading.Lock(),
        stopping=threading.Event(),_mode=lambda:'AUTOMATION',sessions=types.SimpleNamespace(active=lambda:False))
    with actor.claim:
        before=copy.deepcopy(proof);before.update(observed_at=NOW+7.2,finished_at=NOW+7.25)
        ended=n.stopped_receipt(actor,before,self.f.payload,admission,send,
            reason='NEUROBRO_CLARIFICATION_NO_PROGRESS',stopped_at=NOW+7.5)
        assert ended is not None
        c={}
        first=copy.deepcopy(proof);first.update(observed_at=NOW+904,finished_at=NOW+905)
        args=dict(stopped=ended,clock_load=c.get,clock_create=c.setdefault,
            sample_idle=lambda:n.native_digest(proof['rows']))
        assert n.terminal_receipt(actor,first,self.f.payload,{},admission,send,**args) is None
        terminal=n.terminal_receipt(actor,proof,self.f.payload,self.current,admission,send,**args)
        self.assertIsNotNone(terminal)
    r=target.validate_technical_terminal(self.fx.provider,self.current,terminal,now=self.challenge)
    self.assertEqual((r['first_followup'],r['last_followup']),(4,7))
    self.assertEqual(r['provider_delivery_outcome'],'UNKNOWN')
TechnicalTerminalTests.test_browser_and_worker_agree=browser_and_worker_agree
