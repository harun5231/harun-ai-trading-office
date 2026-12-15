"""Observed Binance Futures UI contract; no account or trading controls.

Selectors below were observed on the public Binance Original chart on 2026-11-01.
Only public page navigation, timeframe selection, chart hover/zoom and screenshots
are permitted. Private chart objects, React state and application endpoints are
not used. A changed UI is an explicit technical failure, never a market HOLD.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import math
import re
from urllib.parse import urlsplit

SOURCE = 'BINANCE_USDM_FUTURES_WEBSITE_SCREENSHOT'
VIEWPORT = {'width': 2560, 'height': 1440}
CONTRACT = 'BINANCE_ORIGINAL_VOLUME_ONLY_VISIBLE_UI_20261107_V2'
ROOT = '.chart-widget-root'
TIMEFRAMES = {'15m': '15m', '1h': '1H'}
PERIODS = {'15m': 900000, '1h': 3600000}

# The visible volume labels remain present when Binance omits the old VOL[0]
# DOM keys. Resolve the owned public header, never application/indicator state.
PUBLIC_VOLUME_ROWS = r"""
 const publicVolumeRows=chart=>{
  const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;};
  const pair=location.pathname.match(/^\/en\/futures\/([A-Z0-9]{1,24}USDT)$/);
  if(!pair)return [];
  const base=pair[1].slice(0,-4),number=/^[0-9][0-9,]*(?:\.[0-9]+)?[KMBT]?$/;
  return Array.from(chart.querySelectorAll('.chart-title-row')).filter(visible).flatMap(element=>{
   const controls=new Set(Array.from(element.querySelectorAll('.indicator-title-toolbox')).flatMap(e=>e.innerText.split('\n').map(s=>s.trim())).filter(Boolean));
   const lines=element.innerText.split('\n').map(s=>s.trim()).filter(s=>s&&(!controls.has(s)||number.test(s)));
   if(lines.length<4||lines[0]!=='Vol('+base+')'||!number.test(lines[1])||lines[2]!=='Vol(USDT)'||!number.test(lines[3]))return [];
   // Extra displayed values are not assumed absent just because legacy series
   // keys disappeared. They must vanish through the actual volume settings.
   return [{element,lines,extra_values:lines.slice(4)}];
  });
 };
"""

# This reads only rendered DOM/canvas and the browser's public URL/title. Canvas
# pixels establish that a real chart was drawn; prices are read from visible UI.
OBSERVE = r"""roots => {""" + PUBLIC_VOLUME_ROWS + r"""
 const show=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;};
 const charts=Array.from(document.querySelectorAll('.chart-widget-root')).filter(show);
 const result={url:location.href,title:document.title,timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,chart_count:charts.length};
 if(charts.length!==1)return result;
 const chart=charts[0],canvases=Array.from(chart.querySelectorAll('canvas.scene')).filter(show);
 const chartRect=chart.getBoundingClientRect();
 result.capture_clip={x:0,y:0,width:Math.ceil(chartRect.right),height:Math.ceil(chartRect.bottom)};
 result.canvas_count=canvases.length;
 result.timeframes={};
 for(const [tf,label]of [['15m','15m'],['1h','1H']]){
  const nodes=Array.from(chart.querySelectorAll('div[id]')).filter(e=>e.id===tf&&show(e)&&e.textContent.trim()===label);
  result.timeframes[tf]={count:nodes.length,active:nodes.length===1&&nodes[0].classList.contains('text-PrimaryText')};
 }
 result.header_rows=Array.from(chart.querySelectorAll('.chart-title-row')).filter(show).map(e=>e.innerText);
 const volume=publicVolumeRows(chart),headers=Array.from(chart.querySelectorAll('.chart-title-row')).filter(show);
 const belongsToVolume=e=>volume.length===1&&(volume[0].element.contains(e)||
   (e.contains(volume[0].element)&&Array.from(e.querySelectorAll('.chart-title-row')).filter(show).length===1));
 const keyed=Array.from(chart.querySelectorAll('.chart-title-indicator-container[key]')).filter(e=>show(e)&&e.getAttribute('key')!=='@VOL'&&!belongsToVolume(e));
 result.indicators=keyed.map(e=>({
  id:e.getAttribute('key'),
  visible:Array.from(e.querySelectorAll('.default-label-box')).some(show)}));
 if(volume.length===1)result.indicators.push({id:'@VOL',visible:true});
 for(const row of headers.slice(1)){
  if(volume.length===1&&row===volume[0].element)continue;
  if(keyed.some(e=>e.contains(row)||row.contains(e)))continue;
  // An unfamiliar unkeyed indicator must remain visible to the final strict
  // volume-only guard, rather than disappearing from the observation.
  result.indicators.push({id:null,visible:true});
 }
 result.volume_average_series=Array.from(chart.querySelectorAll('.chart-title-indicator-container--sub [key]'))
  .filter(e=>/^VOL\[\d+\]Series$/.test(e.getAttribute('key'))&&!['VOL[0]Series','VOL[1]Series'].includes(e.getAttribute('key'))&&show(e))
  .map(e=>e.getAttribute('key'));
 if(volume.length===1)result.volume_average_series.push(...volume[0].extra_values.map((_,i)=>'PUBLIC_VOLUME_EXTRA_VALUE_'+(i+1)));
 const original=Array.from(chart.querySelectorAll('*')).filter(e=>e.children.length===0&&show(e)&&e.textContent.trim()==='Original');
 result.original_chart_visible=original.length===1;
 if(canvases.length===1){
  const e=canvases[0],r=e.getBoundingClientRect();result.canvas={x:r.x,y:r.y,width:r.width,height:r.height,pixel_width:e.width,pixel_height:e.height};
  try{const d=e.getContext('2d').getImageData(0,0,e.width,e.height).data,colors=new Set();
   for(let y=0;y<e.height;y+=Math.max(1,Math.floor(e.height/35)))for(let x=0;x<e.width;x+=Math.max(1,Math.floor(e.width/70))){let i=(y*e.width+x)*4;colors.add([d[i],d[i+1],d[i+2],d[i+3]].join(','));}
   result.canvas.sampled_color_count=colors.size;
  }catch(_){result.canvas.pixel_read_failed=true;}
 }
 const price=document.title.split('|')[0].trim();result.visible_price=price;
 result.price_visible=document.body.innerText.includes(price);
 return result;
}"""
SELECT = r"""(roots,tf) => {
 const label=tf==='15m'?'15m':tf==='1h'?'1H':null;
 if(label===null)return false;
 const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return r.width>0&&r.height>0&&s.visibility==='visible';};
 const charts=Array.from(document.querySelectorAll('.chart-widget-root')).filter(visible);
 if(charts.length!==1)return false;
 const buttons=Array.from(charts[0].querySelectorAll('div[id]')).filter(e=>e.id===tf&&visible(e)&&e.textContent.trim()===label);
 if(buttons.length!==1)return false;if(buttons[0].classList.contains('text-PrimaryText'))return true;buttons[0].click();return true;
}"""
DISMISS_TOUR = r"""roots => {
 const nodes=Array.from(document.body.querySelectorAll('*')).filter(e=>{const r=e.getBoundingClientRect();return !e.children.length&&e.textContent.trim()==='Skip'&&r.width>0&&r.height>0;});
 if(nodes.length===1){nodes[0].click();return true;}return false;
}"""
# These controls were observed on the actual public Original chart 2026-11-07.
# Locate the chart's own controls; RPC hover/click performs normal UI actions.
# Never cover/remove DOM or alter pixels to pretend an overlay was disabled.
VOLUME_ONLY = r"""roots => {""" + PUBLIC_VOLUME_ROWS + r"""
 const show=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;};
 const charts=Array.from(document.querySelectorAll('.chart-widget-root')).filter(show);
 if(charts.length!==1)return false;
 const chart=charts[0];
 return {ma_rows:chart.querySelectorAll('.chart-title-indicator-container[key="@MA"]').length,
  volume_rows:publicVolumeRows(chart).length};
}"""
PUBLIC_TOKEN_RISK_NOTICE = r"""roots => {
 const visible=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;};
 const masks=Array.from(document.querySelectorAll('.bn-mask.bn-modal[role="presentation"]')).filter(visible);
 if(!masks.length)return {state:'ABSENT'};
 const dialogs=Array.from(document.querySelectorAll('[role="dialog"]')).filter(visible);
 if(masks.length!==1||dialogs.length!==1||!masks[0].contains(dialogs[0]))return {state:'OTHER'};
 const dialog=dialogs[0],text=e=>e.innerText.replace(/\s+/g,' ').trim();
 if(!dialog.matches('.bn-modal-wrap[aria-label="modal"]')||
    Array.from(document.querySelectorAll('.chart-widget-root')).filter(visible).length!==1)return {state:'OTHER'};
 const volatility='Risk Warning: The price of this token is subject to high volatility, please be aware of the risk.';
 const incident='Risk Warning: There is a security incident related to this token’s protocol. DYOR.';
 const warning=[volatility,incident].find(label=>text(dialog)===label+' I Understand');
 if(!warning)return {state:'OTHER'};
 if(warning===incident){
  // This exact public informational notice was observed on INITUSDT. Require
  // the anonymous navigation pair outside the mask. Never interact with it.
  const guest=(path,label)=>Array.from(document.querySelectorAll('a.f-link[href]')).some(a=>
   visible(a)&&!masks[0].contains(a)&&a.pathname===path&&text(a)===label&&a.origin==='https://accounts.binance.com');
  if(dialog.getAttribute('aria-modal')!=='true'||!guest('/en/login','Log In')||!guest('/en/register','Sign Up'))
   return {state:'OTHER'};
 }
 const actions=Array.from(dialog.querySelectorAll('button,[role="button"],a[href],input,select,textarea')).filter(visible);
 if(actions.length!==1||actions[0].tagName!=='BUTTON'||text(actions[0])!=='I Understand'||
    actions[0].form||dialog.querySelector('form')||dialog.closest('form'))return {state:'OTHER'};
 const button=actions[0],r=button.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
 const hit=document.elementFromPoint(x,y);
 if(button.disabled||button.getAttribute('aria-disabled')==='true'||!hit||!button.contains(hit))return {state:'BLOCKED'};
 return {state:'ACTIONABLE',warning,point:[x,y]};
}"""
MA_CLOSE_CONTROL = r"""roots => {
 const show=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;};
 const charts=Array.from(document.querySelectorAll('.chart-widget-root')).filter(show);
 if(charts.length!==1)return null;
 const rows=charts[0].querySelectorAll('.chart-title-indicator-container[key="@MA"]');
 if(!rows.length)return {present:false};
 if(rows.length!==1||!show(rows[0]))return null;
 const row=rows[0];
 const hitPoint=(element,fractions)=>{
  const r=element.getBoundingClientRect(),y=r.y+r.height/2;
  for(const fraction of fractions){
   const x=r.x+r.width*fraction,hit=document.elementFromPoint(x,y);
   if(hit&&element.contains(hit))return [x,y];
  }
  return null;
 };
 const labels=Array.from(row.querySelectorAll('.default-label-box')).filter(show);
 const hover=labels.map(e=>hitPoint(e,[0.5,0.15,0.85])).find(Boolean)||hitPoint(row,[0.5,0.15,0.85]);
 const buttons=Array.from(row.querySelectorAll('.indicator-title-toolbox [tooltip="Close"]')).filter(show);
 return {present:true,hover,close:buttons.length===1?hitPoint(buttons[0],[0.5]):null};
}"""
VOLUME_CONTROL = r"""roots => {""" + PUBLIC_VOLUME_ROWS + r"""
 const show=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;};
 const charts=Array.from(document.querySelectorAll('.chart-widget-root')).filter(show);
 if(charts.length!==1)return null;
 const rows=publicVolumeRows(charts[0]);if(rows.length!==1)return null;
 const row=rows[0].element,scopes=[row,row.closest('.chart-title-indicator-container--sub'),...row.querySelectorAll('.chart-title-indicator-container--sub')].filter(Boolean);
 const settings=Array.from(new Set(scopes.flatMap(e=>Array.from(e.querySelectorAll('.indicator-title-toolbox [tooltip="Settings"]'))))).filter(show);
 const box=e=>{const r=e.getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height};};
 const actionable=e=>{const r=e.getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return !!hit&&e.contains(hit);};
 return {row:box(row),settings:settings.map(box),settings_actionable:settings.length===1&&actionable(settings[0])};
}"""
VOLUME_SETTINGS = r"""roots => {
 const show=e=>{const r=e.getBoundingClientRect(),s=getComputedStyle(e);return e.isConnected&&s.display!=='none'&&s.visibility!=='hidden'&&r.width>0&&r.height>0;};
 const dialogs=Array.from(document.querySelectorAll('[role="dialog"][aria-label="modal"]')).filter(show);
 if(dialogs.length!==1)return null;
 const d=dialogs[0],headers=Array.from(d.querySelectorAll('*')).filter(e=>show(e)&&!e.children.length&&e.textContent.trim()==='Vol - Volume');
 if(headers.length!==1)return null;
 return ['MAVOL1','MAVOL2'].map(label=>{
  const boxes=Array.from(d.querySelectorAll('[role="checkbox"]')).filter(e=>show(e)&&e.textContent.trim()===label);
  return {label,count:boxes.length,checked:boxes.length===1?boxes[0].getAttribute('aria-checked'):null};
 });
}"""

class WebsiteChartUnavailable(ValueError):
    pass


def need(value, reason='BINANCE_WEBSITE_CHART_UNVERIFIED'):
    if not value:
        raise WebsiteChartUnavailable(reason)


def url_for(symbol):
    need(type(symbol) is str and re.fullmatch(r'[A-Z0-9]{1,24}USDT', symbol) is not None)
    return 'https://www.binance.com/en/futures/' + symbol


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True,
                      allow_nan=False).encode('ascii')


def observation(value, symbol, timeframe):
    need(type(value) is dict and value.get('url') == url_for(symbol)
         and timeframe in TIMEFRAMES and value.get('chart_count') == 1
         and value.get('canvas_count') == 1 and value.get('original_chart_visible') is True)
    title = value.get('title')
    need(type(title) is str and re.fullmatch(
        r'[0-9,.]+ \| ' + re.escape(symbol) + r' USD[ⓈS]-Margined Perpetual Chart \| Binance Futures', title) is not None)
    quote = value.get('visible_price')
    need(type(quote) is str and value.get('price_visible') is True)
    parsed = Decimal(quote.replace(',', ''))
    need(parsed.is_finite() and parsed > 0)
    frames = value.get('timeframes')
    need(type(frames) is dict and set(frames) == set(TIMEFRAMES)
         and frames[timeframe] == {'count': 1, 'active': True}
         and frames['1h' if timeframe == '15m' else '15m'] == {'count': 1, 'active': False})
    need(value.get('timezone') in ('UTC', 'Etc/UTC'))
    box = value.get('canvas')
    need(type(box) is dict and all(type(box.get(k)) in (int, float)
        and math.isfinite(box[k]) for k in ('x', 'y', 'width', 'height'))
         and box['width'] >= 700 and box['height'] >= 250
         and 0 <= box['x'] < VIEWPORT['width'] and 0 <= box['y'] < VIEWPORT['height']
         and box['x']+box['width'] <= VIEWPORT['width']+1
         and box['y']+box['height'] <= VIEWPORT['height']+1
         and box.get('sampled_color_count', 0) >= 8
         and box.get('pixel_read_failed') is not True)
    clip = value.get('capture_clip')
    need(type(clip) is dict and set(clip) == {'x','y','width','height'}
         and clip['x'] == clip['y'] == 0
         and all(type(clip[k]) is int for k in clip)
         and 700 <= clip['width'] <= VIEWPORT['width']
         and 400 <= clip['height'] <= VIEWPORT['height']
         and clip['width'] >= box['x']+box['width']
         and clip['height'] >= box['y']+box['height'])
    return value


def hover_open_time(value):
    rows = value.get('header_rows')
    need(type(rows) is list and rows and type(rows[0]) is str)
    label = rows[0].splitlines()[0].strip()
    need(re.fullmatch(r'\d{4}/\d{2}/\d{2} \d{2}:\d{2}', label) is not None,
         'BINANCE_WEBSITE_VISIBLE_TIME_UNVERIFIED')
    stamp = datetime.strptime(label, '%Y/%m/%d %H:%M').replace(tzinfo=timezone.utc)
    return int(stamp.timestamp()*1000)


def volume_only(value):
    """Require an observed visible volume pane and no price/other indicators."""
    need(type(value) is dict and value.get('indicators') == [
        {'id': '@VOL', 'visible': True}] and value.get('volume_average_series') == [],
        'BINANCE_WEBSITE_VOLUME_ONLY_UNVERIFIED')
    return {'policy': 'CANDLES_AND_VOLUME_ONLY', 'indicators': value['indicators'],
            'volume_average_series': []}


def coverage(snapshot, timeframe, left, right):
    """Verify visible chart endpoints cover every immutable CLOSED CSV row.

    Endpoint timestamps come from the ordinary candle-hover header, not private
    chart state. A two-bar left margin avoids claiming a clipped edge candle.
    The running candle is reported separately and never adds to closed_count.
    """
    symbol = snapshot['symbol'];observation(left, symbol, timeframe);observation(right, symbol, timeframe)
    first, last = hover_open_time(left), hover_open_time(right)
    period = PERIODS[timeframe];rows = snapshot['candles'][timeframe]
    need(first % period == last % period == 0 and first < last
         and first <= rows[0]['open_time']-2*period
         and last >= rows[-1]['open_time']
         and last <= snapshot.get('collection_finished_server_time_ms', snapshot['server_time_ms'])//period*period,
         'BINANCE_WEBSITE_200_CLOSED_RANGE_NOT_VISIBLE')
    closed_last = min(last, snapshot['server_time_ms']//period*period-period)
    count = (last-first)//period+1
    # Measure spacing from rendered hover endpoints. Seeing a long range alone
    # is insufficient: over-zoomed bars can hide bodies/wicks in dense pixels.
    spacing = (right['canvas']['width']-100) / max(1, count-1)
    need(spacing >= 5, 'BINANCE_WEBSITE_CANDLE_READABILITY_UNVERIFIED')
    return {'verification': 'VISIBLE_CANDLE_HOVER_ENDPOINTS_UTC_V1',
        'first_visible_open_time_ms': first,'last_visible_open_time_ms': last,
        'covered_closed_count': (closed_last-first)//period+1,
        'required_closed_count': 200, 'required_first_open_time_ms': rows[0]['open_time'],
        'required_last_close_time_ms': rows[-1]['close_time'],
        'running_candle_visible': last >= snapshot['server_time_ms']//period*period,
        'running_candle_in_closed_count': False,
        'sampled_plot_width_css_px': right['canvas']['width'],
        'observed_candle_spacing_css_px': spacing,
        'minimum_candle_spacing_css_px': 5}
