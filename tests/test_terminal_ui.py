"""Read-only rendering and phase/freshness checks for the new terminal."""
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TerminalUI(unittest.TestCase):
    def test_terminal_responds_to_real_shape_and_goes_quiet_when_off_or_stale(self):
        script = r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
const add = new Map(), elements = new Map();
class Item {
  constructor() { this.dataset={}; this.textContent=''; this.children=[]; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children=children; }
  setAttribute(key,value){this[key]=value;}
  querySelector(){return this.badge??=new Item();}
}
const make = key => elements.get(key) ?? (elements.set(key,new Item()),elements.get(key));
const card = make('neuroCard'); card.dataset.role='neuro';
const ring=make('analysisRing'); ring.dataset.stage='analysis';
globalThis.document={getElementById:make,createElement:()=>new Item(),querySelectorAll:key=>key.includes('data-role')?[card]:[ring]};
globalThis.window={matchMedia:()=>({matches:true}),addEventListener:(name,cb)=>add.set(name,cb)};
const link=(data)=>'data:text/javascript;base64,'+Buffer.from(data).toString('base64');
const bridge=link(fs.readFileSync('assets/office3d/status-controller.js','utf8'));
await import(link(fs.readFileSync('assets/terminal.mjs','utf8').replace('./office3d/status-controller.js',bridge)));
const now=new Date().toISOString();
const data={source:'BINANCE_FUTURES',schema_version:2,status:'ANALYZING',robot_on:true,generated_at:now,robot_checked_at:now,
  employees:[{id:'neuro',status:'WORKING',checked_at:now}],last_decision:{symbol:'BTCUSDT',status:'HOLD'},
  events:[{at:now,agent:'Neurobro',state:'ANALYZING',message:'BTCUSDT <img src=x>'}]};
const emit=()=>add.get('workerSnapshot')({detail:data});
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
"""
        output = subprocess.run(['node', '--input-type=module', '-e', script],
                                cwd=ROOT, capture_output=True, text=True, timeout=20)
        self.assertEqual(output.returncode, 0, output.stdout + output.stderr)
