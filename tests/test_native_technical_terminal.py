import threading
import unittest
from copy import deepcopy
from types import SimpleNamespace
from agent import native_analysis_technical as m

OP='2026-12-08:robot-v9:0:analysis-v9:BLESSUSDT'
REQ='a'*64
GID='b'*64
BASE='analysis-continuation-'+GID
ROOM='https://app.neurobro.ai/a'
TERMINAL='Screenshot belum terbaca. Tidak ada keputusan pasar.'
def sha(v):return m._sha(v.encode())
def descriptor(capture):
    return dict(capture_name='private-source.json',capture_sha256='d'*64,
        observation_sha256=m._sha(m.canonical(capture)))

class TechnicalTerminalReadback(unittest.TestCase):
    def setUp(self):
        self.payload=dict(operation=OP,request_sha256=REQ)
        self.rows=[]
        self.receipts={}
        self.tiles=[]
        for seq in range(8):
            prompt='Pertanyaan generik' if seq not in (0,4) else 'Pesan awal' if seq==0 else 'Koreksi timestamp UTC'
            if seq:
                v=dict(followup_sequence=seq,operation=OP,request_sha256=REQ,
                    initial_reply_sha256=sha(self.rows[-1]['text']),followup_prompt_sha256=sha(prompt),
                    material_send_check={'send_checked_at':1040+seq*3})
                self.receipts[str(seq)+'.intent.json']=m._entry(str(seq)+'.intent.json',v)
            self.tiles.append(dict(row=2*seq,prompt_sha256=sha(prompt),
                file_tile_witnesses=[dict(names=['png1','png2','csv1','csv2'],
                    witness=[dict(name=n,ready=True,matches=1) for n in ('png1','png2','csv1','csv2')])],
                images=[dict(alt=n,visible=True,decoded=dict(complete=True,width=2,height=2))
                    for n in ('png1','png2')]))
            self.rows.extend([dict(role='user',text=prompt),
                               dict(role='assistant',complete=True,text=TERMINAL if seq==7 else 'Reply '+str(seq))])
        self.grant=dict(grant_id=GID,operation=OP,request_sha256=REQ,started_at=1000,expires_at=1900,
            reply_sha256=sha(self.rows[7]['text']),source_observation_sha256='e'*64,next_followup_sequence=4)
        self.admit=m._entry(BASE+'.admitted.json',dict(grant=self.grant,attempt=1,admitted_at=1020))
        self.sent=m._entry(BASE+'.send-attempted.json',dict(grant_id=GID,operation=OP,request_sha256=REQ,attempted_at=1053))
        self.proof=dict(operation=OP,request_sha256=REQ,status='CONNECTED',stage='OBSERVED_WITHOUT_COMPLETION',
            errors=[],stable_snapshot_reads=4,operation_completed=False,orders_sent=0,model_calls=0,
            provider_messages=0,uploads=0,room=dict(day=OP[:10],room_id='1'*32,url=ROOM),page_url=ROOM,
            room_witness=dict(same_loaded_room_verified=True),
            operation_scope=dict(verified=True,reply_complete=True,reply_row=15,unmatched_intents=[]),
            rows=self.rows,receipt_files=self.receipts,file_tiles=self.tiles,observed_at=1901,finished_at=1902)
        self.closed=m._entry(BASE+'.technical-stopped.json',dict(schema_version=1,kind=m.STOPPED,
            operation=OP,request_sha256=REQ,grant_id=GID,attempt=1,reply_sha256=sha(TERMINAL),
            admission_sha256=self.admit['sha256'],first_send_sha256=self.sent['sha256'],
            receipt_files_sha256=m.native_digest(self.receipts),last_followup_sequence=7,
            terminal_reason='NEUROBRO_INPUT_UNREADABLE',stopped_at=1080))
        self.actor=SimpleNamespace(thread=threading.current_thread(),claim=threading.Lock(),
            stopping=threading.Event(),_mode=lambda:'AUTOMATION',sessions=SimpleNamespace(active=lambda:False))
        self.actor.claim.acquire()
        self.addCleanup(self.actor.claim.release)
        self.clock={}
    def verify(self,proof=None,*,stopped=None,idle_ok=True):
        proof=self.proof if proof is None else proof
        return m.terminal_receipt(self.actor,proof,self.payload,descriptor(proof),self.admit,self.sent,
            stopped=self.closed if stopped is None else stopped,
            sample_idle=lambda: m.native_digest(proof['rows']) if idle_ok else None,
            clock_load=self.clock.get, clock_create=self.clock.setdefault)
    def test_changed_fourth_prompt_and_repeated_five_through_seven(self):
        self.assertNotEqual(self.rows[6]['text'],self.rows[8]['text'])
        self.assertEqual(self.rows[10]['text'],self.rows[14]['text'])
        self.assertIsNone(self.verify())
        self.assertEqual(len(self.clock),1)
        self.proof.update(observed_at=1947,finished_at=1948)
        result=self.verify()
        self.assertEqual(result['value']['last_followup_sequence'],7)
        self.assertEqual(result['value']['kind'],m.KIND)
        self.assertNotIn('output',result['value'])
    def test_incomplete_room_unattached_or_rewritten_prior_cannot_retire(self):
        for kind in ('scope','attachment','old_prior','market_body','wrong_grant'):
            proof=deepcopy(self.proof)
            if kind=='scope':proof['operation_scope']['verified']=False
            if kind=='attachment':proof['file_tiles'][4]['images'][0]['decoded']['complete']=False
            if kind=='old_prior':proof['rows'][7]['text']='Edited reply'
            if kind=='market_body':proof['rows'][-1]['text']='ARAH: LONG'
            if kind=='wrong_grant':proof['request_sha256']='c'*64
            self.assertIsNone(self.verify(proof))
        self.assertEqual(self.clock,{})
    def test_no_stop_no_idle_and_no_grace_never_create_terminal(self):
        self.assertIsNone(self.verify(stopped={}))
        self.assertIsNone(self.verify(idle_ok=False))
        self.assertEqual(self.clock,{})
        self.assertIsNone(self.verify())
        self.proof.update(observed_at=1930,finished_at=1931)
        self.assertIsNone(self.verify())
    def test_markers_bound_to_exact_stopped_reply_and_actor(self):
        bad=deepcopy(self.closed); bad['value']['reply_sha256']='f'*64
        self.assertIsNone(self.verify(stopped=bad))
        self.actor.sessions.active=lambda:True
        with self.assertRaisesRegex(ValueError,'BROWSER_NOT_AUTOMATIC'):self.verify()
        self.assertEqual(self.clock,{})
    def test_actor_stopped_receipt_is_bound_before_expiry(self):
        c=dict(self.proof,observed_at=1078,finished_at=1079)
        pos=m.stopped_receipt(self.actor,c,self.payload,self.admit,self.sent,
            reason='NEUROBRO_CLARIFICATION_NO_PROGRESS',stopped_at=1080)
        self.assertEqual(pos,self.closed)
        self.assertIsNone(m.stopped_receipt(self.actor,c,self.payload,self.admit,self.sent,
            reason='NEUROBRO_WEB_PROCESSING_FAILED',stopped_at=1080))
        self.assertIsNone(m.stopped_receipt(self.actor,c,self.payload,self.admit,self.sent,
            reason='NEUROBRO_CLARIFICATION_NO_PROGRESS',stopped_at=1950))
if __name__ == '__main__':
    unittest.main()
