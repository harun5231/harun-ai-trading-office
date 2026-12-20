"""One persistent Neurobro room per Jakarta day, using the existing native UI.

The native transaction still owns uploads, dispatch, completion and receipts.
Only its view of message rows is scoped to this request: older daily discussion
stays on the actual page and remains available to Neurobro and Mini's memory.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import copy
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import stat
import sys
import threading
import time
import uuid
from zoneinfo import ZoneInfo

from .native_human_gate_status import HumanGateObservationUnavailable, _page_url


JOURNAL_NAME = 'neurobro-daily-rooms.sqlite3'
_SETTLE_FULL_HISTORY = object()


class DailyRoomUnavailable(ValueError):
    pass


def need(value):
    if not value:
        raise DailyRoomUnavailable('NEUROBRO_DAILY_ROOM_UNVERIFIED')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
        allow_nan=False)


def identities(rows):
    """Bind real native IDs, roles, text and completion, not upload projections."""
    need(type(rows) is list and all(type(row) is dict for row in rows))
    return [hashlib.sha256(canonical({key: value for key, value in row.items()
        if key != 'attachments'}).encode()).hexdigest() for row in rows]


def _prefix_name(day, room_id, anchors):
    return 'daily-room-prefix-'+hashlib.sha256(canonical(dict(day=day,room_id=room_id,anchors=anchors)).encode()).hexdigest()+'.json'


def read_prefix_snapshot(root, day, room_id, anchors):
    """Read exact old native identities; a snapshot never authorizes Send."""
    from .native_chart_followup import _directory,_private_file,pairs
    directory=_directory(root);name=_prefix_name(day,room_id,anchors)
    try:
        try:raw=_private_file(directory,name,8*1024*1024)
        except FileNotFoundError:return None
    finally:os.close(directory)
    value=json.loads(raw,object_pairs_hook=pairs)
    need(type(value)is dict and set(value)=={'schema_version','kind','day','room_id','anchors','rows'}
        and value['schema_version']==1 and value['kind']=='NATIVE_DAILY_ROOM_PREFIX_V1'
        and value['day']==day and value['room_id']==room_id and value['anchors']==anchors
        and identities(value['rows'])==anchors and all('attachments'not in row for row in value['rows']))
    return dict(name=name,sha256=hashlib.sha256(raw).hexdigest(),bytes=len(raw),value=value)


def retain_prefix_snapshot(root, day, room_id, rows):
    """Preserve native rows before the existing anchor checkpoint advances."""
    from .native_turn_batch import _write
    from .native_chart_followup import _directory
    selected=[{key:value for key,value in row.items()if key!='attachments'}for row in rows]
    anchors=identities(selected)
    value=dict(schema_version=1,kind='NATIVE_DAILY_ROOM_PREFIX_V1',day=day,room_id=room_id,anchors=anchors,rows=selected)
    need(len(canonical(value).encode())<=8*1024*1024)
    _write(root,_prefix_name(day,room_id,anchors),value)
    directory=_directory(root)
    try:os.fsync(directory)
    finally:os.close(directory)
    receipt=read_prefix_snapshot(root,day,room_id,anchors)
    need(receipt is not None and receipt['value']==value)
    return {key:receipt[key]for key in('name','sha256','bytes')}


def prefix_snapshot_matches(root, day, room_id, anchors, rows, *, binding=None, allow_window=True):
    """Verify archived native rows across known history rendering changes."""
    try:
        receipt=read_prefix_snapshot(root,day,room_id,anchors)
        if receipt is None or not rows:return False
        old=receipt['value']['rows']
        semantic=lambda row:{key:value for key,value in row.items()if key not in('id','attachments')}
        def same(prior,current):
            return bool(prior and len(prior)==len(current)and all(semantic(before)==semantic(after)
                and (before.get('role')=='assistant'and before.get('complete')is True
                    and type(after.get('id'))is str and re.fullmatch('[A-Za-z0-9_.:-]{1,160}',after['id'])
                    or identities([before])==identities([after]))for before,after in zip(prior,current)))
        # On re-opening a long, already bound conversation the last completed
        # answer can render twice inside ONE row. Accept only byte-for-byte
        # repetition of the archived assistant text after an exact full pair
        # and the same user request. Never edit the DOM, the archive or a live
        # reply. This path cannot identify a new turn or create a receipt.
        if (allow_window and type(binding) is dict and 4 <= len(rows) < len(old)
                and len(rows) % 2 == 0):
            tail = old[-len(rows):]
            before, after = tail[-1], rows[-1]
            text = before.get('text')
            if (type(text) is str and text and after.get('text') == text + text
                    and before.get('role') == 'assistant' and before.get('complete') is True
                    and before.get('id') != after.get('id')
                    and all(row.get('role') == ('assistant' if i % 2 else 'user')
                            for i, row in enumerate(tail))
                    and same(tail[:-1], rows[:-1])
                    and same([before], [dict(after, text=text)])):
                return True
        if len(rows)>=len(old)and same(old,rows[:len(old)]):return True
        # Neurobro's persisted HTML omits these literal example tags. Cached
        # compose requests must keep their original bytes, so the same exact
        # rendering change can affect later archived screening turns as well.
        # Verify the original authored prompt hash/marker and the WHOLE archived
        # prefix; never normalize arbitrary HTML, text, prices or whitespace.
        if (type(binding)is dict and len(old)>=2 and len(rows)>=len(old)
                and old[0].get('role')=='user'and old[1].get('role')=='assistant'
                and old[1].get('complete')is True and type(old[0].get('text'))is str):
            examples=[]
            for count in(1,2):
                example='Format: '+canonical({'SYMBOLS':['<SIMBOL_USDT_'+str(index)+'>'for index in range(1,count+1)]})+'.'
                examples.append((count,example,example.replace('<SIMBOL_USDT_1>','').replace('<SIMBOL_USDT_2>','')))
            markers=lambda text:set(re.findall(r'(?<![A-Za-z0-9_])HARUN_[a-f0-9]{32}(?![A-Za-z0-9_])',text))
            digest=lambda text:hashlib.sha256(text.replace('\r\n','\n').strip().encode()).hexdigest()
            first=old[0]['text'];authored=[first]
            # After recovery, the existing checkpoint archives the rendered
            # first prompt. Reconstruct only its exact known example clause and
            # require the original authored SHA, not a new identity or alias.
            if (not any(tag in first for tag in('<SIMBOL_USDT_1>','<SIMBOL_USDT_2>'))
                    and sum(first.count(rendered)for _,_,rendered in examples)==1):
                authored.extend(first.replace(rendered,example,1)for _,example,rendered in examples if first.count(rendered)==1)
            if (type(binding.get('marker'))is str and markers(first)=={binding['marker']}
                    and any(digest(text)==binding.get('first_prompt_sha256')for text in authored)):
                restored=[];changed=False;valid=True
                for index,before in enumerate(old):
                    current=before;text=before.get('text')
                    if before.get('role')=='user'and type(text)is str:
                        for count,example,rendered in examples:
                            if (text.count(example)==1 and text.count('<SIMBOL_USDT_1>')==1
                                    and text.count('<SIMBOL_USDT_2>')==count-1):
                                valid=valid and len(markers(text))==1 and index+1<len(old)and old[index+1].get('role')=='assistant'and old[index+1].get('complete')is True
                                current={**before,'text':text.replace(example,rendered,1)};changed=True
                                break
                    restored.append(current)
                if valid and changed and same(restored,rows[:len(old)]):return True
        if allow_window is not True:return False
        if (len(rows)>=2 and len(rows)<len(old)and rows[-2].get('role')=='user'
                and rows[-1].get('role')=='assistant'and rows[-1].get('complete')is True):
            if same(old[-len(rows):],rows):return True
        # A capped native window may show the old suffix followed by one new
        # user/assistant pair. This identifies history, never its new operation.
        if (len(rows)>=4 and rows[-2].get('role')=='user'and rows[-1].get('role')=='assistant'
                and rows[-1].get('complete')is True and len(rows)-2<len(old)):
            return same(old[-(len(rows)-2):],rows[:-2])
        return False
    except (OSError,ValueError,KeyError,TypeError):return False


# The existing production history observer established ordinary BUTTON history
# entries under direct sidebar group labels (including Hari ini). No guessed
# application route, private runtime state or application API is used.
HISTORY_ROWS_JS = r"""root => {
 const norm=s=>String(s||'').replace(/\s+/g,' ').trim();
 const visible=e=>{const s=getComputedStyle(e),r=e.getBoundingClientRect();
  return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&Number(s.opacity)!==0&&r.width>0&&r.height>0;};
 const out=[], buttons=Array.from(root.querySelectorAll('button'));
 for(let index=0;index<buttons.length;index++){
  const e=buttons[index],text=norm(e.innerText);
  if(!text||e.disabled||e.getAttribute('aria-disabled')==='true'||!visible(e))continue;
  if(e.getAttribute('data-analytics-id')||/^(?:Obrolan baru|New chat|Percakapan baru)$/i.test(text))continue;
  let label=null,p=e.parentElement;
  for(let depth=0;p&&depth<7&&p!==document.body&&p!==root;depth++,p=p.parentElement){
   const headings=Array.from(p.querySelectorAll(':scope > h1,:scope > h2,:scope > h3,:scope > [role="heading"],:scope > header,:scope > [data-slot="sidebar-group-label"]'));
   const found=headings.map(n=>norm(n.innerText)).find(t=>/^(?:Hari ini|Kemarin|Today|Yesterday|\d{1,2}\s+\S+(?:\s+\d{4})?|\S+\s+\d{1,2},?\s+\d{4})$/i.test(t));
   if(found){label=found;break;}
  }
  if(label)out.push({index,text,label});
 }
 return out;
}"""

# Passive failure evidence only. Exclude message descendants and input values;
# the private record describes the actual history controls that were rendered.
HISTORY_DIAGNOSTIC_JS = r"""(root, messageSelector) => {
 const visible=e=>{const s=getComputedStyle(e),r=e.getBoundingClientRect();
  return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&Number(s.opacity)!==0&&r.width>0&&r.height>0;};
 const shell=e=>visible(e)&&!e.closest(messageSelector);
 const norm=s=>String(s||'').replace(/\s+/g,' ').trim().slice(0,160);
 const shape=e=>({tag:e.tagName,role:e.getAttribute('role'),slot:e.getAttribute('data-slot'),
  analytics:e.getAttribute('data-analytics-id'),expanded:e.getAttribute('aria-expanded'),
  parent:{tag:e.parentElement?.tagName,role:e.parentElement?.getAttribute('role'),
   slot:e.parentElement?.getAttribute('data-slot')}});
 // Resource Timing observes requests already issued by the page. It never
 // fetches an application endpoint or reads bodies, headers or auth state.
 // Keep only fixed route words: IDs, queries and unknown path segments stay
 // outside this private diagnostic as well as outside the public report.
 const routeWords=new Set(('api v1 v2 v3 chat chats conversation conversations history thread threads auth session sessions verify config message messages me user users folder folders saved prompt prompts completion completions list bootstrap turnstile trpc health init initialize initialization refresh token get balance workspace rpc').split(' '));
 const route=name=>{const u=new URL(name,location.origin);
  const host=u.origin===location.origin?'SAME_ORIGIN':
   /(?:^|\.)neurobro\.ai$/.test(u.hostname)?'NEUROBRO':
   /(?:^|\.)privy\.(?:io|ai)$/.test(u.hostname)?'PRIVY':'OTHER';
  return {origin:host,path:u.pathname.split('/').slice(0,9).map(part=>
   !part?'':routeWords.has(part.toLowerCase())?part.toLowerCase():':redacted').join('/')};};
 let network={available:false,resources:[]};
 try{
  const entries=performance.getEntriesByType('resource').filter(e=>
   e.initiatorType==='fetch'||e.initiatorType==='xmlhttprequest');
  network={available:true,observed_elapsed_ms:Math.round(performance.now()),
   request_count:entries.length,resources:entries.slice(-60).map(e=>({...route(e.name),
    initiator:e.initiatorType,start_ms:Math.round(e.startTime),duration_ms:Math.round(e.duration),
    response_status:Number.isInteger(e.responseStatus)?e.responseStatus:null}))};
 }catch(_){/* Observation failure cannot change the original refusal. */}
 return {
  network,
  buttons:Array.from(root.querySelectorAll('button')).filter(shell).slice(0,100)
   .map(e=>({...shape(e),text:norm(e.innerText),disabled:e.disabled})),
  headings:Array.from(root.querySelectorAll('h1,h2,h3,[role="heading"],[data-slot="sidebar-group-label"]'))
   .filter(shell).slice(0,60).map(e=>({...shape(e),text:norm(e.innerText)})),
  widgets:Array.from(root.querySelectorAll('[role],[data-slot]')).filter(shell).slice(0,100).map(shape)
 };
}"""


# Observe ordinary message DOM and its nearest actual scrollable ancestor.
# The action re-resolves and verifies the same observed container/row IDs. It
# scrolls existing history only; no application state, endpoint or Send control.
HISTORY_OLDER_UI_JS = r"""(messages, request) => {
 const visible=e=>{const s=getComputedStyle(e),r=e.getBoundingClientRect();
  return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&Number(s.opacity)!==0&&r.width>0&&r.height>0;};
 const rows=messages.filter(visible);
 const empty={available:false,message_count:rows.length};
 if(!rows.length)return empty;
 let target=null,depth=0;
 for(let p=rows[0].parentElement;p;p=p.parentElement,depth++){
  const s=getComputedStyle(p);
  if(visible(p)&&/^(?:auto|scroll|overlay)$/.test(s.overflowY)
    &&p.clientHeight>0&&p.scrollHeight>p.clientHeight+1
    &&rows.every(e=>p.contains(e))){target=p;break;}
 }
 if(!target)return empty;
 const rect=target.getBoundingClientRect();
 const observed={available:true,message_count:rows.length,depth,tag:target.tagName,
  role:target.getAttribute('role'),slot:target.getAttribute('data-slot'),
  overflow_y:getComputedStyle(target).overflowY,scroll_top:target.scrollTop,
  client_height:target.clientHeight,scroll_height:target.scrollHeight,
  rectangle:{x:rect.x,y:rect.y,width:rect.width,height:rect.height},
  first_message_id:rows[0].getAttribute('data-message-id'),
  last_message_id:rows[rows.length-1].getAttribute('data-message-id')};
 if(request.action==='observe')return observed;
 const previous=request.observed;
 const keys=['message_count','depth','tag','role','slot','overflow_y',
  'client_height','scroll_height','first_message_id','last_message_id'];
 if(request.action!=='show_oldest'||!previous||!keys.every(k=>(observed[k]??null)===(previous[k]??null)))
  return {...observed,scrolled:false,after_scroll_top:target.scrollTop};
 target.scrollTo({top:0,behavior:'instant'});
 return {...observed,scrolled:true,after_scroll_top:target.scrollTop};
}"""


# A control must be keyboard reachable on the rendered chat page. Do not
# activate an inert/disabled control or go through a dialog or security UI.
HISTORY_NAV_KEYBOARD_JS = r"""(button, requireFocus) => {
 if(button.tagName!=='BUTTON'||button.getAttribute('data-analytics-id')!=='nav.chat'
    ||button.disabled||button.getAttribute('aria-disabled')==='true'||button.tabIndex<0
    ||button.closest('[inert],[aria-hidden="true"]')||!button.isConnected)return false;
 const s=getComputedStyle(button),r=button.getBoundingClientRect();
 if(s.display==='none'||s.visibility!=='visible'||Number(s.opacity)===0||r.width<=0||r.height<=0)return false;
 const visible=e=>{const s=getComputedStyle(e),r=e.getBoundingClientRect();
  return s.display!=='none'&&s.visibility!=='hidden'&&Number(s.opacity)!==0&&r.width>0&&r.height>0;};
 if(Array.from(document.querySelectorAll('dialog[open],[aria-modal="true"],[role="alertdialog"]')).some(visible))return false;
 return !requireFocus||document.activeElement===button;
}"""


class DailyRoomHistory:
    def __init__(self, room):
        self.room = room

    def rows(self):
        room = self.room
        result = room.bridge.page.locator('html').evaluate(HISTORY_ROWS_JS,
            timeout=room.bridge._timeout(2500))
        need(type(result) is list and all(type(row) is dict and set(row) == {'index', 'text', 'label'}
            and type(row['index']) is int and row['index'] >= 0
            and type(row['text']) is str and row['text']
            and type(row['label']) is str and row['label'] for row in result))
        return result

    def open_sidebar(self, *, check_status=None):
        room = self.room
        need((check_status or room.bridge.status)() == 'CONNECTED')
        selector = getattr(room.native, 'CURRENT_CHAT_NAV', None)
        need(type(selector) is str and selector)
        navigation = room.original_visible(selector)
        need(len(navigation) == 1 and navigation[0].is_enabled())
        if navigation[0].get_attribute('aria-expanded') == 'true':
            return  # An already open sidebar may still be loading its rows.
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        try:
            # A trial click never fires the control. If pointer actionability
            # times out, a normal keyboard activation cannot double-toggle it.
            navigation[0].click(trial=True, timeout=room.bridge._timeout(1800))
        except PlaywrightTimeout:
            need((check_status or room.bridge.status)() == 'CONNECTED')
            if self.rows():
                return  # React finished opening/loading history during the trial.
            navigation = room.original_visible(selector)
            need(len(navigation) == 1 and navigation[0].is_enabled())
            control = navigation[0]
            if control.get_attribute('aria-expanded') == 'true':
                return
            if check_status is None:
                room.composer()
            else:
                room.composer(check_status=check_status)
            timeout = room.bridge._timeout(1500)
            need(control.evaluate(HISTORY_NAV_KEYBOARD_JS, False, timeout=timeout) is True)
            control.focus(timeout=room.bridge._timeout(1500))
            need((check_status or room.bridge.status)() == 'CONNECTED')
            need(control.evaluate(HISTORY_NAV_KEYBOARD_JS, True, timeout=room.bridge._timeout(1500)) is True)
            if control.get_attribute('aria-expanded') == 'true' or self.rows():
                return
            # No forced click or injected events. The existing room identity /
            # transcript checks remain the only authority for selecting it.
            control.press('Enter', timeout=room.bridge._timeout(1500))
            return
        need((check_status or room.bridge.status)() == 'CONNECTED')
        if navigation[0].get_attribute('aria-expanded') != 'true':
            navigation[0].click(timeout=room.bridge._timeout(5000))

    def select(self, row, *, occurrence=0, check_status=None):
        room = self.room
        need((check_status or room.bridge.status)() == 'CONNECTED')
        # Loading a conversation adds message/tool buttons before the sidebar.
        # Re-resolve its observed title/label instead of reusing a stale global
        # button index. Duplicate titles retain their history occurrence.
        matches = [item for item in self.rows()
            if (item['text'], item['label']) == (row['text'], row['label'])]
        need(type(occurrence) is int and 0 <= occurrence < len(matches))
        selected = matches[occurrence]
        # No owner draft is discarded by a history selection.
        if check_status is None:
            room.composer()
        else:
            room.composer(check_status=check_status)
        target = room.bridge.page.locator('button').nth(selected['index'])
        need(target.is_visible() and target.is_enabled()
            and ' '.join(target.inner_text().split()) == row['text'])
        if check_status is not None:
            need(check_status() == 'CONNECTED')
        target.click(timeout=room.bridge._timeout(5000))


class DailySend:
    """Durable uncertainty witness immediately before the unchanged Send click."""
    def __init__(self, room, locator):
        self.room, self.locator = room, locator

    def __getattr__(self, name):
        return getattr(self.locator, name)

    def click(self, *args, **kwargs):
        self.room.before_send()
        return self.locator.click(*args, **kwargs)


class DailyRoomStore:
    def __init__(self, archive_root):
        self.root = Path(archive_root)
        self.path = self.root / JOURNAL_NAME

    @contextmanager
    def open(self):
        # Reuse the production chart archive's admitted private persistent root.
        from .native_chart_followup import _directory
        directory = _directory(self.root)
        fd = None
        db = None
        try:
            fd = os.open(JOURNAL_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                0o600, dir_fd=directory)
            before = os.fstat(fd)
            need(stat.S_ISREG(before.st_mode) and before.st_uid == os.geteuid()
                and before.st_nlink == 1 and stat.S_IMODE(before.st_mode) == 0o600)
            anchored = '/proc/self/fd/' + str(directory) + '/' + JOURNAL_NAME
            db = sqlite3.connect(anchored, timeout=3, isolation_level=None)
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA journal_mode=DELETE')
            db.execute('PRAGMA synchronous=FULL')
            db.execute('CREATE TABLE IF NOT EXISTS daily_rooms(day TEXT PRIMARY KEY, '
                'room_id TEXT NOT NULL UNIQUE, state TEXT NOT NULL, '
                'url TEXT, anchors TEXT NOT NULL, binding TEXT NOT NULL, updated_at REAL NOT NULL)')
            current = os.stat(JOURNAL_NAME, dir_fd=directory, follow_symlinks=False)
            need((before.st_dev, before.st_ino) == (current.st_dev, current.st_ino))
            yield db
            current = os.stat(JOURNAL_NAME, dir_fd=directory, follow_symlinks=False)
            need((before.st_dev, before.st_ino) == (current.st_dev, current.st_ino))
        finally:
            if db is not None:
                db.close()
            if fd is not None:
                os.close(fd)
            os.close(directory)


def _absence_snapshot(root, day):
    from .native_screening_recovery import _room_record
    from .native_received_analysis import native_digest

    record = _room_record(root, day, allow_sent=True)
    snapshot = record.pop('_journal_snapshot')
    need(snapshot['state'] == 'SENT' and record['anchors'] == [])
    return 'initial-analysis-absence-' + native_digest(snapshot) + '.json', record


def _initial_absence(root, record, pointer):
    """Read the immutable observation. A navigation hint cannot retire a Send."""
    from .native_chart_followup import _directory, _private_file, pairs
    from .native_received_analysis import MAX_CAPTURE, digest, text_sha
    from .native_analysis_terminal import ended_initial_wait
    from .native_received_screening import read_ended_return

    old = {key: pointer[key] for key in ('operation', 'request_sha256')}
    pin = pointer['capture_sha256']
    need(re.fullmatch('[a-f0-9]{64}', pin) and re.fullmatch('[a-f0-9]{64}', old['request_sha256'])
        and record['marker'] == 'HARUN_' + text_sha(old['operation'])[:32])
    folder = _directory(root)
    try:
        name = 'received-analysis-observation-' + digest(old)[:16] + '-' + pin + '.json'
        raw = _private_file(folder, name, MAX_CAPTURE)
    finally:
        os.close(folder)
    need(hashlib.sha256(raw).hexdigest() == pin)
    proof = json.loads(raw, object_pairs_hook=pairs)
    search = proof['analysis_history_absence']
    ended = proof['analysis_ended_return']
    prompt = proof['rendered_prompt_receipt']['rendered_prompt']
    need(all(proof[key] == value for key, value in old.items()) and proof['room'] == record
        and text_sha(prompt.strip()) == record['first_prompt_sha256']
        and proof['stage'] == 'OBSERVED_WITHOUT_COMPLETION' and not proof['errors']
        and proof['status'] == 'CONNECTED' and proof['stable_snapshot_reads'] == 4
        and proof['room_initial_state'] == 'SENT' and proof['operation_completed'] is False
        and ended_initial_wait(ended) and read_ended_return(root, old) == ended
        and search['kind'] == 'NATIVE_INITIAL_ANALYSIS_EXHAUSTED_V1'
        and search['sidebar_unchanged'] is search['actor_owned'] is True
        and 0 < search['choices_count'] == search['selected_count'] == search['stable_count']
        and search['target_matches'] == search['stamp_mentions'] == search['marker_mentions'] == 0)
    return search, prompt.split('Waktu data: ', 1)[1].split('.', 1)[0]


def retain_initial_absence(root, payload, record, capture):
    """Index a saved search by the exact SENT preimage, without changing it."""
    from .native_received_analysis import digest, native_digest
    from .native_turn_batch import _write

    name, current = _absence_snapshot(root, record['day'])
    need(current == record and capture['payload_sha256'] == native_digest(payload))
    pointer = dict(operation=payload['operation'], request_sha256=payload['request_sha256'],
                   capture_sha256=digest(capture))
    _initial_absence(root, record, pointer)
    _write(root, name, pointer, replace=True)


def _initial_successor(room, rows):
    """Only a distinct, normally admitted Top 50 request can clear a foreign selection."""
    from .native_analysis_terminal import _read_json, _analysis_cycle
    from .native_received_analysis import validate, GENERIC_ACTION, native_digest
    from .neurobro_reply import advisory_analysis

    root = room.store.root
    name, record = _absence_snapshot(root, room.day)
    pointer = _read_json(root, name)
    if pointer is None:
        return False
    cycle = _analysis_cycle(pointer['operation'])
    new = validate(dict(action=GENERIC_ACTION, payload=room._payload))
    need(cycle and cycle[:10] == room.day and _analysis_cycle(new['operation']) == cycle
        and new['operation'] != pointer['operation'] and new['request_sha256'] != pointer['request_sha256']
        and advisory_analysis(new) and room.room_id == record['room_id'] and room.bridge.page.url == record['url'])
    search, stamp = _initial_absence(root, record, pointer)
    need(not rows or (rows[-1].get('role') == 'assistant' and rows[-1].get('complete') is True
        and all(record['marker'] not in row['text'] and stamp not in row['text'] for row in rows)))
    room.composer()
    choices = room.history.rows()
    if not choices:
        room.history.open_sidebar()
        until = room.bridge._until(5)
        while room.bridge.clock() < until:
            need(room.bridge.status() == 'CONNECTED')
            choices = room.history.rows()
            if choices:
                break
            room.bridge.page.wait_for_timeout(100)
    need(len(choices) == search['choices_count']
        and native_digest([[row['text'], row['label']] for row in choices]) == search['choices_sha256']
        and room.full_turns() == rows and room.bridge.page.url == record['url'])
    room.composer()
    room.offset, room.prefix = 0, []
    room.original_fresh()
    need(not room.full_turns() and _absence_snapshot(root, room.day) == (name, record))
    room._analysis_terminal_successor = True  # Repeat the empty-prefix check before click.
    return True


class DailyRoom:
    def __init__(self, bridge, native, archive_root, *, wall_clock=time.time, history=None):
        self.bridge, self.native, self.wall_clock = bridge, native, wall_clock
        self.store = DailyRoomStore(archive_root)
        self.lock = threading.RLock()
        self.original_fresh = bridge._fresh_conversation
        self.original_turns, self.original_visible = bridge._turns, bridge._visible
        self.offset = 0
        self.prefix = []
        self.day = self.room_id = None
        self.mode = None
        self._connection = None
        self._prepared = False
        self._analysis_terminal_successor = False
        self._binding = {}
        self._payload = None
        self._history_windows = []
        self.history = history if history is not None else DailyRoomHistory(self)
        need(type(getattr(native, 'MESSAGE', None)) is str)
        # Install once, before NativeFileTurnReader captures these methods.
        bridge._fresh_conversation = self.fresh
        bridge._turns, bridge._visible = self.turns, self.visible

    @property
    def conversation_id(self):
        need(self.day is not None and self.room_id is not None)
        return 'neurobro:' + self.day + ':' + self.room_id

    def full_turns(self):
        # Native _turns calls _visible; suppress only our offset while reading
        # the complete real DOM. No attachment or assistant text is synthesized.
        current = self.bridge._visible
        try:
            self.bridge._visible = self.original_visible
            return self.original_turns()
        finally:
            self.bridge._visible = current

    def verify_prefix(self, rows):
        need(len(rows) >= self.offset and len(self.prefix) == self.offset)
        if identities(rows[:self.offset]) == self.prefix:
            return
        need(prefix_snapshot_matches(self.store.root, self.day, self.room_id,
            self.prefix, rows, binding=None, allow_window=False))

    def turns(self):
        rows = self.full_turns()
        self.verify_prefix(rows)
        return rows[self.offset:]

    def visible(self, selector):
        nodes = self.original_visible(selector)
        send = getattr(getattr(self.bridge, '_dom_contract', None), 'send', None)
        if send is not None and selector == send:
            return [DailySend(self, locator) for locator in nodes]
        if selector == self.native.MESSAGE:
            # FileTurnReader takes a second native-node snapshot. Its unchanged
            # count-race handling can resample a growing assistant turn.
            self.verify_prefix(self.full_turns())
            return nodes[self.offset:]
        return nodes

    def evidence(self):
        rows = self.full_turns()
        self.verify_prefix(rows)
        return {'schema_version': 1, 'day': self.day, 'room_id': self.room_id,
            'conversation_id': self.conversation_id, 'mode': self.mode,
            'operation_offset': self.offset, 'full_turn_count': len(rows),
            'prefix_sha256': hashlib.sha256(canonical(self.prefix).encode()).hexdigest(),
            'journal': JOURNAL_NAME}

    @staticmethod
    def matches(rows, anchors, binding, state, *, archive_root=None, prefix_identity=None):
        reconciliation = binding.get('identifier_reconciliation')
        if reconciliation is not None:
            if archive_root is None or not isinstance(reconciliation, dict):
                return False
            from .native_screening_recovery import (matches_identifier_binding,
                identifier_checkpoint_verified)
            if anchors == reconciliation.get('original_anchors'):
                return matches_identifier_binding(rows, anchors, binding, archive_root)
            if not identifier_checkpoint_verified(anchors, binding, archive_root):
                return False
        if anchors and len(rows) >= len(anchors) and identities(rows[:len(anchors)]) == anchors:
            return True
        # A reloaded history page may contain only its already anchored tail.
        # Admit that exact suffix, including message IDs and completion, only
        # after a complete user/assistant pair. Active-request prefix checks
        # remain unchanged and cannot accept a changing or unknown tail.
        if (2 <= len(rows) < len(anchors)
                and rows[-2].get('role') == 'user'
                and rows[-1].get('role') == 'assistant'
                and rows[-1].get('complete') is True
                and identities(rows) == anchors[-len(rows):]):
            return True
        if not rows:
            return not anchors and state == 'PREPARED'
        # Reload can prepend older history or replace temporary message IDs.
        # The exact authored prompt hash plus a legacy marker or a dated
        # ranked template identify the room. The marker stays in the journal;
        # later assistant text/IDs are not a durable conversation identifier.
        # This fallback does not relax verify_prefix within an active request.
        marker = binding.get('marker')
        for row in rows:
            text = row.get('text')
            if row.get('role') != 'user' or type(text) is not str:
                continue
            text = text.replace('\r\n', '\n').strip()
            if hashlib.sha256(text.encode()).hexdigest() != binding.get('first_prompt_sha256'):
                continue
            values = set(re.findall(r'(?<![A-Za-z0-9_])HARUN_[a-f0-9]{32}(?![A-Za-z0-9_])', text))
            if type(marker) is str and values == {marker}:
                return True
            if type(marker) is str and not values and re.fullmatch('HARUN_[a-f0-9]{32}', marker):
                from .neurobro_reply import archived_analysis_prompt
                from .native_data_files import dated_pending_prompt
                if archived_analysis_prompt(text) or dated_pending_prompt(text):
                    return True
        if archive_root is not None and type(prefix_identity)is tuple and len(prefix_identity)==2:
            return prefix_snapshot_matches(archive_root,*prefix_identity,anchors,rows,
                binding=binding if state=='BOUND'else None)
        return False

    def _history_status(self, read, until, *, loading_older=False):
        """Re-read the full native gate after a transient root-locator timeout.

        A history scroll can temporarily stall Chromium while it mounts earlier
        turns. Retry only the status read on the same document URL. Do not replay
        the scroll, open another chat, or assume that the loader has cleared.
        """
        page = self.bridge.page
        url = page.url
        # The loader and the verification observer both inspect the document.
        # One propagates Playwright's exception, the other reports a bounded
        # observer timeout. Neither one is a successful gate observation.
        attempt = 0
        while True:
            try:
                status = read()
            except Exception as error:
                locator_timeout = (type(error).__name__ == 'TimeoutError'
                    and type(error).__module__.startswith('playwright.')
                    and 'Locator.evaluate: Timeout' in str(error)
                    and 'waiting for locator("html")' in str(error))
                observation_timeout = (isinstance(error, HumanGateObservationUnavailable)
                    and str(error) in ('HUMAN_GATE_UI_READ_TIMEOUT', 'HUMAN_GATE_UI_OBSERVATION_DEADLINE')
                    and type(error.observation) is dict and error.observation.get('reason') == str(error))
                if not (locator_timeout or observation_timeout) or (attempt >= 2 and not loading_older):
                    raise
                _page_url(page, url)
                attempt += 1
                delay = min(750, 150 * attempt)
                if self.bridge.clock() + delay / 1000 >= until:
                    raise
                page.wait_for_timeout(delay)
                _page_url(page, url)
                if self.bridge.clock() >= until:
                    raise
                continue
            if attempt:
                _page_url(page, url)
                need(self.bridge.clock() < until)
            return status

    def restore(self, anchors, binding, state, *, prefix_identity=None, target=None, check_status=None, first_search=None):
        """Select owned history. A screening target can require more than room identity.

        The target returns True for an observed operation, False for a fully
        bound room without it, and None if the transcript is still unverified.
        An absent target requires a full settling budget after actual selection.
        """
        prefix_identity=prefix_identity or(self.day,self.room_id)
        self._history_windows = []
        status_read = check_status or (lambda: self.bridge.status())
        navigation = {'check_status': check_status} if check_status is not None else {}
        poll_milliseconds = 250 if target is not None else 50
        # A root SPA URL identifies no chat. Reopen ordinary observed history
        # entries, and admit only the room whose actual native messages match.
        self.composer(**navigation)
        choices = self.history.rows()
        if not choices:
            self.history.open_sidebar(**navigation)
            # Opening the rail schedules React rendering. Its first empty DOM
            # snapshot does not establish that the owned room is absent.
            history_until = self.bridge._until(5)
            while self.bridge.clock() < history_until:
                status = self._history_status(status_read, history_until)
                need(status in ('CONNECTED', 'UNAVAILABLE'))
                if status == 'CONNECTED':
                    choices = self.history.rows()
                    if choices:
                        break
                self.bridge.page.wait_for_timeout(min(poll_milliseconds,
                    max(1, int((history_until-self.bridge.clock())*1000))))
        hints = binding.get('history_titles', [])
        occurrences, ordered = {}, []
        for row in choices:
            key = row['text'], row['label']
            occurrence = occurrences.get(key, 0)
            occurrences[key] = occurrence + 1
            ordered.append((row, occurrence))
        if first_search is not None:
            need(not anchors and state == 'BOUND' and target is None)
            ordered = first_search.order(ordered)
        else:
            ordered.sort(key=lambda item: item[0]['text'] not in hints)
        for candidate, (row, occurrence) in enumerate(ordered):
            if target is not None and self.bridge.clock() >= self.bridge.operation_deadline:
                raise DailyRoomUnavailable('NEUROBRO_DAILY_ROOM_HISTORY_DEADLINE')
            # Passive evidence uses only observations already reached below.
            # Never poll, match, navigate or read a draft for this diagnostic.
            selected = False; before = rows = observed_rows = status = matched = None
            samples = stable = 0; disposition = 'EXCEPTION'
            started = time.monotonic() if candidate == 0 else None
            try:
                if first_search is not None:
                    if self.bridge.clock() + 3 >= self.bridge.operation_deadline:
                        raise DailyRoomUnavailable('NEUROBRO_DAILY_ROOM_HISTORY_DEADLINE')
                    first_search.advance()
                before = identities(self.full_turns())
                self.history.select(row, occurrence=occurrence, **navigation)
                selected = True
                started_wait = self.bridge.clock()
                # Reading four stable native snapshots of a long transcript
                # can outlast five seconds. Preserve the overall actor deadline
                # and reserve time for the final session and identity checks.
                budget = 5
                if first_search is not None and first_search.current not in first_search.seen:
                    budget = min(12, max(1, self.bridge.operation_deadline - started_wait - 4))
                until = self.bridge._until(budget)
                complete_window = until >= started_wait + 5
                previous, stable = None, 0
                older_attempted = False
                target_state = None
                while self.bridge.clock() < until:
                    try:
                        status = self._history_status(status_read, until)
                    except HumanGateObservationUnavailable as error:
                        if str(error) != 'HUMAN_GATE_UI_OBSERVATION_DEADLINE':
                            raise
                        status = 'UNAVAILABLE'
                    if status == 'UNAVAILABLE':
                        # Native detection can be unavailable while this selected
                        # history room renders. Wait within its existing budget;
                        # never resubmit, create a room or interact with a challenge.
                        previous, stable, target_state = None, 0, None
                        self.bridge.page.wait_for_timeout(poll_milliseconds)
                        continue
                    need(status == 'CONNECTED')
                    rows = self.full_turns()
                    samples += 1
                    if first_search is not None:
                        first_search.check(rows)
                    matched = self.matches(rows, anchors, binding, state, archive_root=self.store.root,prefix_identity=prefix_identity)
                    target_state = target(rows) if target is not None else None
                    if matched and (target is None or target_state is True):
                        disposition = 'MATCHED'
                        return rows
                    # A saved title is only a navigation hint. Load its older UI
                    # history, then require the exact unchanged identity contract.
                    unique_hint = (row['text'] in hints and sum(
                        (choice['text'], choice['label']) == (row['text'], row['label'])
                        for choice in choices) == 1)
                    if (not older_attempted and unique_hint and state == 'BOUND'
                            and (2 <= len(rows) < len(anchors) or (target is not None
                                and matched and target_state is None and len(rows) >= 2))
                            and rows[-2].get('role') == 'user'
                            and rows[-1].get('role') == 'assistant'
                            and rows[-1].get('complete') is True):
                        older_attempted = True
                        options = {'prefix_identity': prefix_identity, **navigation}
                        if target is not None:
                            options['target'] = target
                        restored = self.restore_older(rows, anchors, binding, state, **options)
                        if restored is _SETTLE_FULL_HISTORY:
                            # The first short window and its timer predate the
                            # older rows. Require a fresh settling window using
                            # the same gate, target, identity and outer deadline.
                            started_wait = self.bridge.clock()
                            until = self.bridge._until(5)
                            complete_window = until >= started_wait + 5
                            previous, stable, target_state = None, 0, None
                            continue
                        if restored is not None:
                            observed_rows = restored
                            disposition = 'RESTORED_OLDER'
                            return restored
                    # For a missing target, the strict target check has already
                    # matched the entire prefix. Rehydrated assistant DOM IDs
                    # are not progress through that same archived prefix.
                    observed = anchors if target_state is False else identities(rows)
                    stable = stable + 1 if observed == previous else 0
                    previous = observed
                    if ((target is None or target_state is None) and observed != before
                            and stable >= 3 and rows and rows[-1].get('complete') is True):
                        disposition = 'FOREIGN_STABLE'
                        if first_search is not None and first_search.foreign(rows, row):
                            return rows  # Evidence only, never a matched room.
                        break  # Loaded another historical room; inspect no reply there.
                    self.bridge.page.wait_for_timeout(poll_milliseconds)
                else:
                    disposition = 'TIMEOUT'
                    if target_state is False and complete_window and stable >= 3:
                        current = self.full_turns()
                        final_target = target(current)
                        if final_target is not None and self.matches(current, anchors, binding, state,
                                archive_root=self.store.root, prefix_identity=prefix_identity):
                            disposition = 'MATCHED' if final_target else 'TARGET_NOT_OBSERVED'
                            return current
                    if target is not None and not complete_window:
                        raise DailyRoomUnavailable('NEUROBRO_DAILY_ROOM_HISTORY_DEADLINE')
            finally:
                if first_search is not None and first_search.suspect:
                    first_search.save()
                if candidate == 0:
                    try:
                        self.retain_first_restore_candidate(row, occurrence, anchors, binding, state,
                            rows if observed_rows is None else observed_rows, selected=selected,
                            status=status, matched=matched if disposition != 'RESTORED_OLDER' else None,
                            samples=samples, stable=stable, disposition=disposition,
                            elapsed=time.monotonic()-started, before=before,
                            exception_class=(sys.exc_info()[0].__name__
                                if disposition == 'EXCEPTION' and sys.exc_info()[0] else None))
                    except BaseException:
                        pass  # Evidence never changes the original return/error.
        self.retain_restore_failure(choices)
        raise DailyRoomUnavailable('NEUROBRO_DAILY_ROOM_NOT_FOUND')

    def retain_first_restore_candidate(self, choice, occurrence, anchors, binding, state, rows,
            *, selected, status, matched, samples, stable, disposition, elapsed, exception_class, before=None):
        """Best-effort bounded PRIVATE evidence; never a room admission receipt.

        Raw rows are retained only for known native fields without credential
        patterns. Missing/oversize/sensitive observations are explicit; hashes
        and whitespace comparisons never authorize a room or alter its journal.
        """
        try:
            sensitive = re.compile(r'(?i)(?:\bsk-[A-Za-z0-9_-]{12,}|'
                r'\b(?:api[_ -]?key|api[_ -]?secret|secret[_ -]?key|client[_ -]?secret|'
                r'authorization|bearer|password|access[_ -]?token|refresh[_ -]?token)'
                r'\b(?:[\'"]?\s*[:=]|\s+\S)|'
                r'(?<![A-Za-z0-9])[A-Za-z0-9]{64,}(?![A-Za-z0-9]))')
            safe = lambda value, size: (value if type(value) is str and len(value) <= size
                and sensitive.search(value) is None else None)
            text_sha = lambda text: hashlib.sha256(text.encode()).hexdigest()
            digest = lambda value: value if type(value) is str and re.fullmatch('[a-f0-9]{64}', value) else None
            payload = self._payload if type(self._payload) is dict else {}
            marker = binding.get('marker')
            marker = marker if type(marker) is str and re.fullmatch('HARUN_[a-f0-9]{32}', marker) else None
            observed = rows if type(rows) is list else None
            record = dict(schema_version=1, kind='NATIVE_DAILY_ROOM_FIRST_CANDIDATE_V1',
                at=time.time(), source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                day=self.day if type(self.day) is str and re.fullmatch(r'\d{4}-\d\d-\d\d',self.day) else None,
                room_id=self.room_id if type(self.room_id) is str and re.fullmatch('[a-f0-9]{32}',self.room_id) else None,
                state=state if state in ('CLAIMED','PREPARED','SENT','BOUND') else None,
                operation=safe(payload.get('operation'), 160), request_sha256=digest(payload.get('request_sha256')),
                anchors_sha256=text_sha(canonical(anchors)), first_prompt_sha256=digest(binding.get('first_prompt_sha256')),
                marker=marker, candidate=dict(index=0, occurrence=occurrence,
                    button_index=choice.get('index') if type(choice.get('index')) is int else None,
                    title=safe(choice.get('text'), 256), label=safe(choice.get('label'), 80),
                    title_sha256=text_sha(choice['text']) if type(choice.get('text')) is str else None),
                selected=selected, status=status if status in ('CONNECTED','UNAVAILABLE','LOGIN_REQUIRED','CHALLENGE_REQUIRED','BUSY') else None,
                matches_result=matched if type(matched) is bool else None, disposition=disposition,
                samples=samples, stable=stable, elapsed_seconds=elapsed, exception_class=safe(exception_class,80),
                rows_observed=observed is not None, native_row_count=len(observed) if observed is not None else None,
                rows_observation='LAST_EXISTING_NATIVE_READ' if observed is not None else 'NOT_REACHED',
                before_identities_sha256=text_sha(canonical(before)) if type(before) is list else None,
                native_rows=None, full_rows_retained=False, row_diagnostics=[],
                diagnostic_browser_inputs_performed=False, model_calls=0, journal_database_writes=0)
            if observed is not None:
                # Metadata is bounded independently of the raw-row byte budget.
                summary = observed if len(observed) <= 128 else observed[:2]+observed[-2:]
                record['row_diagnostics_truncated'] = len(summary) != len(observed)
                for row in summary:
                    text = row.get('text') if type(row) is dict else None
                    if type(text) is not str:
                        record['row_diagnostics'].append({'text_observed': False})
                        continue
                    normalized = text.replace('\r\n', '\n').strip()
                    record['row_diagnostics'].append(dict(role=row.get('role') if row.get('role') in
                        ('user','assistant','unknown') else None, complete=row.get('complete') if type(row.get('complete')) is bool else None,
                        id=safe(row.get('id'),160), text_characters=len(text), text_sha256=text_sha(text),
                        normalized_sha256=text_sha(normalized), whitespace_sha256=text_sha(re.sub(r'\s+', ' ', normalized)),
                        first_prompt_hash_matches=text_sha(normalized)==binding.get('first_prompt_sha256'),
                        bound_marker_present=bool(marker and re.search(r'(?<![A-Za-z0-9_])'+re.escape(marker)+r'(?![A-Za-z0-9_])',text))))
                known = {'role','text','id','complete','attachments'}
                supported = (len(observed) <= 128 and all(type(row) is dict and set(row) <= known
                    and type(row.get('text')) is str and row.get('role') in ('user','assistant','unknown')
                    and sensitive.search(row['text']) is None
                    and (row.get('id') is None or safe(row['id'],160) == row['id'])
                    and (row.get('complete') is None or type(row['complete']) is bool)
                    and type(row.get('attachments',[])) is list
                    and all(type(name) is str and safe(name,256) == name for name in row.get('attachments',[]))
                    for row in observed))
                if supported:
                    raw = canonical(observed)
                    record['native_rows_sha256'] = text_sha(raw)
                    if len(raw.encode()) <= 120000 and sensitive.search(raw) is None:
                        record.update(native_rows=observed, full_rows_retained=True)
                    else:
                        record['raw_omission_reason'] = 'SENSITIVE_OR_OVERSIZE'
                else:
                    record['raw_omission_reason'] = 'UNSUPPORTED_OR_OVERSIZE'
            if len(canonical(record).encode()) > 131072:
                record.update(native_rows=None, full_rows_retained=False, raw_omission_reason='BYTE_LIMIT')
            if len(canonical(record).encode()) > 131072:
                return
            from .native_turn_batch import _write
            _write(self.store.root, 'on-daily-room-first-candidate.json', record, replace=True)
        except Exception:
            pass  # Includes serialization, write, replace and writer cleanup.

    def retain_history_window(self, rows, anchors, binding, container):
        """Persist actual identities before any older-history scroll."""
        actual = identities(rows)
        record = {'at': self.wall_clock(), 'native_row_count': len(rows),
            'stored_anchor_count': len(anchors),
            'anchors_sha256': hashlib.sha256(canonical(anchors).encode()).hexdigest(),
            'native_identities_sha256': hashlib.sha256(canonical(actual).encode()).hexdigest(),
            'original_prompt_hash_present': any(row.get('role') == 'user'
                and type(row.get('text')) is str
                and hashlib.sha256(row['text'].replace('\r\n', '\n').strip().encode()).hexdigest()
                    == binding.get('first_prompt_sha256') for row in rows),
            'native_rows': [{'identity_sha256': digest,
                'matching_anchor_indices': [i for i, anchor in enumerate(anchors) if anchor == digest],
                'expected_tail_index': len(anchors) - len(rows) + index,
                'expected_tail_match': (0 <= len(anchors) - len(rows) + index < len(anchors)
                    and digest == anchors[len(anchors) - len(rows) + index]),
                'role': row.get('role'), 'id': row.get('id'), 'complete': row.get('complete'),
                'text_characters': len(row.get('text', '')),
                'text_sha256': hashlib.sha256(row.get('text', '').encode()).hexdigest()}
                for index, (row, digest) in enumerate(zip(rows, actual))],
            'scroll_container': container}
        self._history_windows.append(record)
        # This diagnostic is required before the UI action so the original
        # mismatch survives a subsequent failure or browser recovery.
        from .native_turn_batch import _write
        _write(self.store.root, 'on-daily-room-window.json', {
            'schema_version': 1, 'day': self.day, 'room_id': self.room_id,
            'windows': self._history_windows}, replace=True)

    def restore_older(self, rows, anchors, binding, state, *, prefix_identity=None, target=None,
                      check_status=None):
        """Load older messages in the observed room, without changing matches."""
        until = self.bridge._until(20)
        status_read = check_status or (lambda: self.bridge.status())
        poll_milliseconds = 250 if target is not None else 50
        def read_gate():
            return self._history_status(status_read, until)

        while self.bridge.clock() < until:
            need(read_gate() == 'CONNECTED')
            self.composer(check_status=read_gate)  # Preserve an owner draft or unsent attachments.
            messages = self.bridge.page.locator(self.native.MESSAGE)
            container = messages.evaluate_all(HISTORY_OLDER_UI_JS, {'action': 'observe'})
            need(type(container) is dict)
            self.retain_history_window(rows, anchors, binding, container)
            if (container.get('available') is not True
                    or container.get('message_count') != len(rows)):
                return None  # No unambiguous actual message scroll container.
            need(read_gate() == 'CONNECTED')
            action = messages.evaluate_all(HISTORY_OLDER_UI_JS,
                {'action': 'show_oldest', 'observed': container})
            after = messages.evaluate_all(HISTORY_OLDER_UI_JS, {'action': 'observe'})
            self.retain_history_window(self.full_turns(), anchors, binding,
                {**after, 'phase': 'AFTER_SCROLL', 'action_result': action})
            if type(action) is not dict or action.get('scrolled') is not True:
                return None  # The observed container changed before input.
            previous_count = len(rows)
            advancement_until = min(until, self.bridge._until(5))
            while self.bridge.clock() < advancement_until:
                # A busy renderer can take longer than the five-second progress
                # poll. Let the in-flight status read settle within the original
                # 20s history budget and the native operation deadline. Recheck
                # this same scroll once it settles, never repeat the UI action.
                status = self._history_status(status_read, until, loading_older=True)
                need(status in ('CONNECTED', 'UNAVAILABLE'))
                if status == 'CONNECTED':
                    current = self.full_turns()
                    if self.matches(current, anchors, binding, state, archive_root=self.store.root,
                            prefix_identity=prefix_identity or(self.day,self.room_id)):
                        result = target(current) if target is not None else True
                        if result is True:
                            return current
                        # False means the selected, owned history is complete
                        # but the requested turn is absent. Stop scrolling;
                        # restore() must re-read before it can return any rows.
                        if (result is False and state == 'BOUND' and anchors
                                and len(current) >= len(anchors)
                                and current[-1].get('role') == 'assistant'
                                and current[-1].get('complete') is True):
                            return _SETTLE_FULL_HISTORY
                    if (len(current) > previous_count and current[-1].get('role') == 'assistant'
                            and current[-1].get('complete') is True):
                        rows = current
                        break
                self.bridge.page.wait_for_timeout(poll_milliseconds)
            else:
                after = messages.evaluate_all(HISTORY_OLDER_UI_JS, {'action': 'observe'})
                self.retain_history_window(self.full_turns(), anchors, binding,
                    {**after, 'phase': 'NO_ADVANCEMENT', 'action_result': action})
                return None  # Loading did not advance; never keep scrolling.
        return None

    def retain_restore_failure(self, choices):
        """Keep the failed history observation before any browser recovery."""
        directory = descriptor = None
        temporary = '.on-daily-room-restore-' + uuid.uuid4().hex + '.tmp'
        try:
            rows = self.full_turns()
            composer = self.original_visible(self.bridge._dom_contract.composer)
            drafts = [item.input_value() for item in composer]
            controls = self.bridge.page.locator('html').evaluate(
                HISTORY_DIAGNOSTIC_JS, self.native.MESSAGE,
                timeout=self.bridge._timeout(2500))
            record = {'schema_version': 1, 'reason': 'NEUROBRO_DAILY_ROOM_NOT_FOUND',
                'at': self.wall_clock(), 'day': self.day, 'room_id': self.room_id,
                'history_choice_count': len(choices), 'history_choices': choices[:100],
                'history_windows': self._history_windows,
                'controls': controls, 'page_url_sha256': hashlib.sha256(
                    self.bridge.page.url.encode()).hexdigest(),
                'composer': [{'characters': len(value), 'empty': not value,
                    'sha256': hashlib.sha256(value.encode()).hexdigest()} for value in drafts],
                'native_rows': [{'role': row.get('role'), 'complete': row.get('complete'),
                    'text_characters': len(row.get('text', '')),
                    'text_sha256': hashlib.sha256(row.get('text', '').encode()).hexdigest()}
                    for row in rows[:100]], 'diagnostic_browser_inputs_performed': False}
            raw = canonical(record).encode()
            need(len(raw) <= 131072)
            from .native_chart_followup import _directory
            directory = _directory(self.store.root)
            name = 'on-daily-room-restore.json'
            try:
                prior = os.stat(name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                need(stat.S_ISREG(prior.st_mode) and prior.st_uid == os.geteuid()
                    and prior.st_nlink == 1 and stat.S_IMODE(prior.st_mode) == 0o600)
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600, dir_fd=directory)
            with os.fdopen(descriptor, 'wb') as output:
                descriptor = None
                output.write(raw); output.flush(); os.fsync(output.fileno())
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        except Exception:
            pass  # Evidence collection must not change the original refusal.
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if directory is not None:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
                os.close(directory)

    def fresh(self):
        need(self._connection is not None and not self._prepared)
        db = self._connection
        selected = db.execute('SELECT room_id,state,url,anchors,binding FROM daily_rooms '
            'WHERE day=?', (self.day,)).fetchone()
        rows = self.full_turns()
        if selected is None:
            prior = db.execute('SELECT 1 FROM daily_rooms LIMIT 1').fetchone()
            self.room_id = uuid.uuid4().hex
            prompt = self.native.user_prompt(self._payload)
            need(type(prompt) is str and prompt)
            self._binding = {'first_prompt_sha256': hashlib.sha256(
                prompt.replace('\r\n', '\n').strip().encode()).hexdigest(),
                'marker': self._payload['marker'], 'history_titles': []}
            # Claim before any New chat interaction. The first irreversible
            # Send additionally commits SENT, before its actual UI click.
            db.execute('INSERT INTO daily_rooms VALUES(?,?,?,?,?,?,?)',
                (self.day, self.room_id, 'CLAIMED', None, '[]', canonical(self._binding), self.wall_clock()))
            if prior:
                self.mode = 'NEW_DAY'
                self.composer()
                self.offset, self.prefix = 0, []
                composer = self.original_fresh()
                rows = self.full_turns()
                need(not rows)
            else:
                self.mode = 'ADOPTED_CURRENT'
                composer = self.composer()
        else:
            self.room_id, state, url, encoded, binding = selected
            anchors, self._binding = json.loads(encoded), json.loads(binding)
            need(type(anchors) is list and type(self._binding) is dict
                and state in ('CLAIMED', 'PREPARED', 'SENT', 'BOUND'))
            if state == 'SENT' and not anchors and _initial_successor(self, rows):
                rows = []
                state = 'PREPARED'
            if state == 'CLAIMED':
                # No Send can precede PREPARED/SENT. Native New chat clears a
                # selection only; it does not create a persisted chat. Resume
                # an interrupted selection while retaining this exact claim.
                self.composer()
                prior = db.execute('SELECT 1 FROM daily_rooms WHERE day<>? LIMIT 1',
                    (self.day,)).fetchone()
                if prior and rows:
                    self.offset, self.prefix = 0, []
                    self.original_fresh()
                    rows = self.full_turns()
                    need(not rows)
                state = 'PREPARED' if not rows else 'BOUND'
                anchors = identities(rows)
            if not self.matches(rows, anchors, self._binding, state, archive_root=self.store.root,
                    prefix_identity=(self.day,self.room_id)):
                rows = self.restore(anchors, self._binding, state)
            elif state == 'BOUND' and self.bridge.page.url == url:
                from .native_file_upload import recover_interrupted_png_upload
                if recover_interrupted_png_upload(self.bridge, self.native, self._payload):
                    rows = self.full_turns()
                    need(self.matches(rows, anchors, self._binding, state, archive_root=self.store.root,
                        prefix_identity=(self.day,self.room_id)))
            self.mode = 'REUSED'
            composer = self.composer()
        complete_tail=not rows or rows[-1].get('role') == 'assistant'and rows[-1].get('complete') is True
        if not complete_tail:
            from .native_analysis_terminal import terminal_tail_for_successor as analysis_terminal_tail
            from .native_received_screening import terminal_tail_for_successor
            try:
                self._analysis_terminal_successor = analysis_terminal_tail(self, rows, self._payload)
                complete_tail = self._analysis_terminal_successor or terminal_tail_for_successor(self, rows, self._payload)
            except (OSError,ValueError,KeyError,TypeError):complete_tail=False
        need(complete_tail)
        self.offset, self.prefix = len(rows), identities(rows)
        if not rows:
            # A conclusive pre-Send failure may be followed by another request.
            # Bind that first actual prompt, not the abandoned draft request.
            prompt = self.native.user_prompt(self._payload)
            need(type(prompt) is str and prompt)
            self._binding.update(first_prompt_sha256=hashlib.sha256(
                prompt.replace('\r\n', '\n').strip().encode()).hexdigest(),
                marker=self._payload['marker'])
        self._binding['history_titles'] = [row['text'] for row in self.history.rows()]
        retain_prefix_snapshot(self.store.root,self.day,self.room_id,rows)
        db.execute('UPDATE daily_rooms SET state=?,url=?,anchors=?,binding=?,updated_at=? WHERE day=?',
            ('BOUND' if rows else 'PREPARED', self.bridge.page.url, canonical(self.prefix),
                canonical(self._binding), self.wall_clock(), self.day))
        self.bridge.uploaded_names = []  # Native fresh-chat upload admission, per request.
        from .native_analysis_material import is_analysis
        if is_analysis(self._payload):
            self.bridge._harun_initial_upload_payload = self._payload
        self._prepared = True
        return composer

    def before_send(self):
        need(self._connection is not None and self._prepared)
        if self._analysis_terminal_successor:
            rows = self.full_turns()
            need(len(rows) == self.offset and identities(rows) == self.prefix)
            self._analysis_terminal_successor = False
        self._connection.execute('UPDATE daily_rooms SET state=?,updated_at=? WHERE day=?',
            ('SENT', self.wall_clock(), self.day))

    def composer(self, *, check_status=None):
        status = self.bridge.status() if check_status is None else check_status()
        need(status == 'CONNECTED')
        composers = self.original_visible(self.bridge._dom_contract.composer)
        need(len(composers) == 1 and not composers[0].input_value())
        previews = self.bridge._preview_scope(composers[0])
        need(not previews.locator('img').count()
            and not previews.locator(':scope > div.mb-2.ml-4').count()
            and not (self.bridge._dom_contract == self.native.RAIL_INPUT_GROUP
                and previews.locator("[data-slot='attachment-group'], [data-slot='attachment']").count()))
        return composers[0]

    @contextmanager
    def operation(self, payload):
        with self.lock, self.store.open() as db:
            self.day = datetime.fromtimestamp(self.wall_clock(), ZoneInfo('Asia/Jakarta')).date().isoformat()
            self._connection, self._prepared, self._payload = db, False, payload
            self._analysis_terminal_successor = False
            def checkpoint():
                if self._prepared:
                    rows = self.full_turns()
                    self.verify_prefix(rows)
                    # A partial streaming row is not a stable room anchor. Keep
                    # the already authenticated prefix so its later completion
                    # can be read without a resend or creating another room.
                    stable = rows if (not rows or rows[-1].get('role') == 'assistant'
                        and rows[-1].get('complete') is True) else rows[:self.offset]
                    self._binding['history_titles'] = [row['text'] for row in self.history.rows()]
                    retain_prefix_snapshot(self.store.root,self.day,self.room_id,stable)
                    db.execute('UPDATE daily_rooms SET state=CASE WHEN ? THEN ? ELSE state END, '
                        'anchors=?,binding=?,updated_at=? WHERE day=?',
                        (bool(stable), 'BOUND', canonical(identities(stable)), canonical(self._binding),
                            self.wall_clock(), self.day))
            try:
                yield self
            except BaseException:
                try:
                    checkpoint()
                except Exception:
                    pass  # Retain the original failure and existing room claim.
                raise
            else:
                checkpoint()
            finally:
                self.bridge._harun_initial_upload_payload = None
                self._connection = None
