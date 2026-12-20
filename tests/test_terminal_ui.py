"""Read-only rendering and phase/freshness checks for the new terminal."""
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TerminalUI(unittest.TestCase):
    def run_terminal(self, assertions):
        script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
const add = new Map(), elements = new Map(), media = {matches:true}, animations=[];
class Item {
  constructor() { this.dataset={}; this.textContent=''; this.children=[]; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) {
    this.children=children;
    children.forEach((item,i)=>Object.assign(item,{offsetLeft:i*60,offsetTop:i*20,offsetWidth:60,offsetHeight:20}));
  }
  animate() {
    const animation={target:this,cancel(){this.cancelled=true;}};
    animations.push(animation);return animation;
  }
  setAttribute(key,value){this[key]=value;}
  querySelector(){return this.badge??=new Item();}
}
const make = key => elements.get(key) ?? (elements.set(key,new Item()),elements.get(key));
const agent = make('agentCard'); agent.dataset.role='agent';
const card = make('neuroCard'); card.dataset.role='neuro';
const trade = make('tradeCard'); trade.dataset.role='binance';
const risk = make('riskCard'); risk.dataset.role='risk';
const exec = make('execRing'); exec.dataset.stage='execution';
const ring=make('analysisRing'); ring.dataset.stage='analysis';
globalThis.document={getElementById:make,createElement:()=>new Item(),querySelectorAll:key=>key.includes('data-role')?[card,trade,risk,agent]:key.includes('data-stage')?[ring,exec]:[make('balance')]};
globalThis.window={matchMedia:()=>media,addEventListener:(name,cb)=>add.set(name,cb)};
const link=(data)=>'data:text/javascript;base64,'+Buffer.from(data).toString('base64');
const bridge=link(fs.readFileSync('assets/office3d/status-controller.js','utf8'));
await import(link(fs.readFileSync('assets/terminal.mjs','utf8').replace(/\.\/office3d\/status-controller\.js(\?v=\d+)?/,bridge)));
const now=new Date().toISOString();
const data={source:'BINANCE_FUTURES',schema_version:2,status:'ANALYZING',robot_on:true,generated_at:now,robot_checked_at:now,
  employees:[{id:'neuro',status:'WORKING',checked_at:now}],last_decision:{symbol:'BTCUSDT',status:'HOLD'},
  events:[{at:now,agent:'Neurobro',state:'ANALYZING',message:'BTCUSDT <img src=x>'}]};
const emit=()=>add.get('workerSnapshot')({detail:data});
""" + assertions
        output = subprocess.run(['node', '--input-type=module', '-e', script],
                                cwd=ROOT, capture_output=True, text=True, timeout=20)
        self.assertEqual(output.returncode, 0, output.stdout + output.stderr)

    def test_terminal_responds_to_real_shape_and_goes_quiet_when_off_or_stale(self):
        self.run_terminal(r"""
emit();
assert.equal(ring.dataset.active,'true');
assert.equal(card.dataset.active,'true');
assert.equal(make('terminalLastCoin').textContent,'BTCUSDT');
assert.match(make('terminalHistory').children[0].children[1].textContent,/<img src=x>/);
assert.equal(make('terminalTicker').children[0].textContent,'BTCUSDT');
const existingTicker=make('terminalTicker').children[0]; emit(); assert.equal(make('terminalTicker').children[0],existingTicker);
data.robot_on=false;data.status='OFF';emit();
assert.equal(ring.dataset.active,'false');assert.equal(card.dataset.active,'false');
assert.equal(make('terminalRobot').textContent,'OFF');
data.robot_on=true;data.status='ANALYZING';data.robot_checked_at='2020-01-01T00:00:00Z';emit();
assert.equal(card.dataset.active,'false');assert.equal(make('terminalRobot').textContent,'Belum diketahui');
assert.equal(make('terminalLastCoin').textContent,'—');
""")

    def test_recovery_is_separate_from_active_analysis_execution_and_pending_limit(self):
        self.run_terminal(r"""
data.employees=[];
data.status='WAITING';
data.pending_entry_symbols=['SOLUSDT'];
data.wait_reason='ANALYSIS_CLARIFICATION_RECOVERY_PENDING';
data.last_decision={symbol:'INITUSDT',status:'Analisis belum terverifikasi',failure_code:'NEUROBRO_BROWSER_OUTCOME_UNKNOWN'};
emit();
assert.equal(make('terminalPending').textContent,'SOLUSDT');
assert.equal(make('terminalLastCoin').textContent,'INITUSDT');
assert.equal(ring.dataset.recovering,'true');
assert.equal(ring.dataset.active,'false');
assert.equal(card.dataset.active,'false');
assert.equal(exec.dataset.active,'false');
assert.equal(trade.dataset.active,'false');
data.analysis_blocked=true;emit();
assert.equal(ring.dataset.recovering,'false');
data.analysis_blocked=false;data.wait_reason='ROBOT_CAPACITY_FULL';emit();
assert.equal(ring.dataset.recovering,'false');
data.status='ENTRY_PENDING';data.wait_reason='ANALYSIS_RESPONSE_RECOVERY_UNVERIFIED';emit();
assert.equal(ring.dataset.recovering,'false');
assert.equal(exec.dataset.active,'false');
data.status='VALIDATING';emit();
assert.equal(risk.dataset.active,'true');
assert.equal(ring.dataset.active,'true');
assert.equal(card.dataset.active,'false');
data.status='EXECUTING';data.execution_gateway={connected:false};data.active_positions=1;emit();
assert.equal(exec.dataset.active,'false');
data.execution_gateway={connected:true};emit();
assert.equal(exec.dataset.active,'true');
data.status='HOLD';emit();
assert.equal(exec.dataset.active,'false');
assert.equal(ring.dataset.active,'false');
data.status='WAITING';emit();
assert.equal(ring.dataset.recovering,'true');
data.robot_on=false;data.status='OFF';emit();
assert.equal(ring.dataset.recovering,'false');
""")

    def test_changed_values_animate_once_and_stop_when_offline_or_reduced(self):
        self.run_terminal(r"""
media.matches=false;
emit();make('balance').textContent='10';await Promise.resolve();
assert.equal(animations.length,0);
data.events.push({...data.events[0],message:'SOLUSDT'});
data.last_decision={symbol:'SOLUSDT',status:'HOLD'};
emit();make('balance').textContent='12';await Promise.resolve();
assert.equal(animations.length,5); // two log rows, two chips and one visible number
assert.equal(animations.filter(a=>a.target===make('balance')).length,1);
emit();await Promise.resolve();
assert.equal(animations.length,5);
data.status='OFFLINE';emit();
assert.ok(animations.every(a=>a.cancelled));
data.status='ANALYZING';emit();await Promise.resolve();
media.matches=true;
data.last_decision={symbol:'ETHUSDT',status:'HOLD'};
emit();make('balance').textContent='11';await Promise.resolve();
assert.equal(make('terminalLastCoin').textContent,'ETHUSDT');
assert.equal(animations.length,5);
""")

    def test_live_status_moves_just_the_current_role_and_replaces_rows(self):
        self.run_terminal(r"""
data.execution_gateway={connected:true};
const office=data.office_live={checked_at:now,rankings:[],tasks:[],focus:null};
const item={symbol:'SOLUSDT',rank:3};
office.rankings=[{...item,status:'LONG'},{symbol:'ETHUSDT',rank:2,status:'HOLD'},
    {symbol:'ZECUSDT',rank:6,status:'SHORT'}, {symbol:'UNVERIFIEDUSDT',rank:4,status:'NOEXEC'},
    {symbol:'BTCUSDT',rank:1,status:'HOLD'}, {symbol:'XRPUSDT',rank:7,status:'HOLD'}];
for (const [phase,role] of [['COMPOSE',agent],['SEND',agent],['ANALYZE',card],['REVIEW',agent],['VALIDATE',risk],['EXECUTE',trade],['PROTECT',trade]]) {
  office.tasks=[{...item,phase}];emit();
  for (const current of [agent,card,risk,trade]) {
    assert.equal(current.dataset.active,String(current===role));
    assert.equal(current.badge.textContent,current===role?'Aktif':'Tidak Aktif');
  }
  assert.equal(ring.dataset.returning,String(phase==='REVIEW'));
  assert.equal(make('terminalCoin').textContent,'SOLUSDT');
  assert.equal(String(make('terminalRank').textContent),'3');
}
const ranking=make('terminalRanking');
assert.deepEqual(ranking.children.map(tr=>tr.children[1].textContent),['BTCUSDT','ETHUSDT','SOLUSDT','ZECUSDT','XRPUSDT']);
office.rankings[3]={symbol:'ENAUSDT',rank:8,status:'LONG'};
office.rankings.shift();
office.tasks=[{...item,phase:'REVIEW'},{symbol:'XRPUSDT',rank:7,phase:'PROTECT'}];emit();
assert.equal(agent.dataset.active,'true');assert.equal(trade.dataset.active,'true');
assert.equal(ranking.children[4].children[1].textContent,'ENAUSDT');
office.checked_at=new Date(Date.now()-10000).toISOString();emit();
assert.equal(trade.dataset.active,'false');assert.equal(agent.dataset.active,'false');
assert.equal(make('terminalCoin').textContent,'—');
office.checked_at=now;office.tasks=[];office.focus=item;data.status='POSITION_PROTECTED';emit();
assert.equal(make('terminalCoin').textContent,'SOLUSDT');assert.equal(trade.dataset.active,'false');
data.status='OFFLINE';emit();
assert.equal(make('terminalCoin').textContent,'—');assert.equal(ranking.children.length,1);
""")
