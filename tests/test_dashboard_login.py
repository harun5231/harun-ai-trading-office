"""Use the existing DOM harness with synthetic office responses and no network."""
import unittest

import test_dashboard_contract as dashboard


class LoginPanelTests(unittest.TestCase):
    run_dom = dashboard.DashboardContract.run_dom

    def test_503_is_only_a_ticket_failure_and_session_recovers_without_another_post(self):
        self.run_dom(r"""
const banner=make('p','neurobroOwnerNotice'); root.append(banner);
data.research.status='UNAVAILABLE'; data.robot.robot_on=true;
await connect(); open('neurobro');
responseOverride=url=>url.endsWith('/neurobro/login/start')?
  {ok:false,status:503,json:async()=>({error:'CHALLENGE_REQUIRED',ticket:'invalid'})}:null;
document.getElementById('neurobroLogin').click(); await flush();
assert.match(content.textContent,/Tautan browser belum tersedia \(HTTP 503\)/);
assert.doesNotMatch(content.textContent,/Login belum terhubung|verifikasi manusia|CHALLENGE_REQUIRED|invalid/i);
assert.equal(banner.hidden,true);
assert.equal(document.getElementById('neurobroLoginOpen'),null);
open('robot'); assert.doesNotMatch(content.textContent,/MENUNGGU (LOGIN|VERIFIKASI)/);
clock+=5000; data.research.status='CONNECTED'; data.research.checked_at=now();
[...intervals.values()][0](); await flush(); open('neurobro');
assert.equal(document.getElementById('neurobroStatus').dataset.status,'CONNECTED');
assert.doesNotMatch(content.textContent,/503|Login belum terhubung/);
const posts=calls.filter(c=>c.method==='POST');
assert.equal(posts.length,1);
assert.ok(posts[0].url.endsWith('/neurobro/login/start'));
assert.equal(posts[0].headers.Accept,undefined);
assert.equal(data.robot.robot_on,true);
""")

    def test_409_busy_does_not_open_another_handoff(self):
        self.run_dom(r"""
data.research.status='CONNECTED'; await connect(); open('neurobro');
responseOverride=url=>url.endsWith('/neurobro/login/start')?{ok:false,status:409}:null;
document.getElementById('neurobroLogin').click(); await flush();
assert.match(content.textContent,/Browser sedang digunakan/);
assert.doesNotMatch(content.textContent,/Login belum terhubung|verifikasi manusia/i);
data.research.status='LOGIN_IN_PROGRESS'; [...intervals.values()][0](); await flush();
assert.equal(document.getElementById('neurobroLogin'),null);
assert.doesNotMatch(content.textContent,/Browser sedang digunakan/);
assert.equal(calls.filter(c=>c.method==='POST').length,1);
""")

    def test_one_visible_announcement_then_passive_queue_through_reconnection(self):
        self.run_dom(r"""
const banner=make('p','neurobroOwnerNotice'); root.append(banner);
let alerts=0;
banner.setAttribute=(name,value)=>{if(name==='role'&&value==='alert')alerts++;banner.attributes[name]=value;};
const refresh=async()=>{clock+=5000;data.research.checked_at=now();[...intervals.values()][0]();await flush();};
const lastRead=()=>calls.filter(c=>c.url.endsWith('/office/status')).at(-1);
data.research.status='CHALLENGE_REQUIRED';
data.research_owner_action={action:'VERIFY',requires_owner:true,incident_id:'a'.repeat(64),checked_at:now(),notify:false};
document.hidden=true; await connect();
assert.equal(lastRead().headers.Accept,undefined); assert.equal(alerts,0);
assert.equal(banner.attributes.role,'note');
document.hidden=false; data.research_owner_action.notify=true; await refresh();
assert.equal(lastRead().headers.Accept,'application/json;profile=harun-visible');
assert.equal(alerts,1); assert.equal(banner.hidden,false);
assert.match(banner.textContent,/MENU → LOGIN NEURO → BUKA BROWSER LOGIN.*SELESAI LOGIN/);
await refresh(); assert.equal(alerts,1);
data.research_owner_action.notify=false;
for(const status of ['UNAVAILABLE','LOGIN_IN_PROGRESS','CHALLENGE_REQUIRED']){
  data.research.status=status; await refresh(); assert.equal(alerts,1); assert.equal(banner.hidden,false);
}
open('robot'); document.getElementById('apiDisconnect').click(); assert.equal(banner.hidden,true);
data.research.status='UNAVAILABLE'; await connect();
assert.equal(alerts,1); assert.equal(banner.attributes.role,'note'); assert.equal(banner.hidden,false);
data.research.status='CONNECTED'; delete data.research_owner_action; await refresh();
assert.equal(banner.hidden,true); assert.equal(banner.textContent,'');
data.research.status='CHALLENGE_REQUIRED';
data.research_owner_action={action:'VERIFY',requires_owner:true,incident_id:'b'.repeat(64),checked_at:now(),notify:true};
await refresh(); assert.equal(alerts,2);
assert.equal(calls.filter(c=>c.method==='POST').length,0);
""")

    def test_login_menu_retains_verified_incident_as_passive_help_until_recovery(self):
        self.run_dom(r"""
const banner=make('p','neurobroOwnerNotice');root.append(banner);
const label=()=>document.getElementById('neurobroMenuStatus').textContent;
const help=()=>document.getElementById('neurobroVerifyHelp');
const refresh=async state=>{clock+=5000; data.research.checked_at=now(); data.research.status=state;
  [...intervals.values()][0](); await flush();};
data.research.status='UNAVAILABLE';
data.research_owner_action={action:'VERIFY',requires_owner:true,incident_id:'a'.repeat(64),checked_at:now(),notify:false};
await connect(); open('neurobro');
assert.equal(banner.attributes.role,'note');
assert.match(label(),/Verifikasi manusia diperlukan/);
assert.equal(help().attributes.role,'note');
assert.match(help().textContent,/LOGIN NEURO.*BUKA BROWSER LOGIN.*browser VPS.*SELESAI LOGIN/);
await refresh('LOGIN_IN_PROGRESS');
assert.match(help().textContent,/Kembali ke tab browser VPS/);
assert.equal(document.getElementById('neurobroLogin'),null);
await refresh('UNAVAILABLE');assert.match(label(),/Verifikasi manusia/);
delete data.research_owner_action;await refresh('CONNECTED');
assert.equal(help(),null);assert.equal(label(),'Terhubung');assert.equal(banner.hidden,true);
await refresh('UNAVAILABLE');assert.equal(help(),null);
assert.doesNotMatch(label(),/Verifikasi/);
assert.equal(calls.filter(c=>c.method==='POST').length,0);
""")

    def test_stale_or_incomplete_evidence_never_announces(self):
        self.run_dom(r"""
const banner=make('p','neurobroOwnerNotice'); root.append(banner);
data.research.status='CHALLENGE_REQUIRED'; data.research.checked_at=new Date(clock-120000).toISOString();
data.research_owner_action={action:'VERIFY',requires_owner:true,incident_id:'invalid',checked_at:now(),notify:true};
await connect();
assert.equal(banner.hidden,true); assert.doesNotMatch(content.textContent,/MENUNGGU VERIFIKASI/);
data.research_owner_action.incident_id='c'.repeat(64); data.research_owner_action.requires_owner=false;
data.research.status='UNAVAILABLE'; [...intervals.values()][0](); await flush();
assert.equal(banner.hidden,true); assert.equal(calls.filter(c=>c.method==='POST').length,0);
""")


if __name__ == '__main__':
    unittest.main()
