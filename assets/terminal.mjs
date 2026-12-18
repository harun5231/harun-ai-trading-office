// Display only: consume the existing workerSnapshot bridge without new requests.
import { createStatusController } from './office3d/status-controller.js';

const roleIds = { agent: ['market', 'reviewer'], neuro: ['neuro'], risk: ['risk'], binance: ['trading', 'position'] };
const phaseLabels = {
  OFF: 'OFF', IDLE: 'Siaga', WAITING: 'Menunggu', SCREENING: 'Screening',
  ANALYZING: 'Analisis', VALIDATING: 'Validasi risiko', EXECUTING: 'Eksekusi',
  HOLD: 'HOLD', ENTRY_PENDING: 'LIMIT menunggu', POSITION_PROTECTED: 'Posisi terlindungi',
  NEEDS_REVIEW: 'Perlu ditinjau', EXECUTION_BLOCKED: 'Eksekusi terhambat',
  PROTECTION_INCOMPLETE: 'Proteksi belum lengkap', READY_FOR_EXECUTION: 'Siap eksekusi',
  REJECTED: 'Ditolak', CLOSED: 'Ditutup', INSUFFICIENT_ACTIONABLE_SETUPS: 'Belum ada setup layak'
};
const stages = { SCREENING: 'top50', ANALYZING: 'analysis', VALIDATING: 'analysis', EXECUTING: 'execution' };
const tickerSymbol = /\b[A-Z0-9]{1,24}USDT\b/g;
const wibClock = new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta', hour:'2-digit', minute:'2-digit', second:'2-digit'});
const byId = id => document.getElementById(id);
const roleCards = [...document.querySelectorAll('.terminal-role[data-role]')];
const rings = [...document.querySelectorAll('.terminal-flow [data-stage]')];
const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
const keys = new WeakMap();
const text = (id,value) => {
  const node = byId(id);
  if (node && node.textContent !== value) node.textContent = value;
};
const node = (tag, value) => {
  const el = document.createElement(tag); el.textContent = value; return el;
};
function change(parent, identity, render, animate, axis = 'Y') {
  if (!parent || keys.get(parent) === identity) return false;
  const hadContent = keys.has(parent);
  keys.set(parent, identity);
  parent.replaceChildren(...render());
  if (hadContent && animate && !motion.matches && typeof parent.animate === 'function') {
    parent.getAnimations?.().forEach(animation => animation.cancel());
    parent.animate([{opacity:.65,transform:'translate'+axis+'('+(axis==='X'?12:3)+'px)'},{opacity:1,transform:'translateY(0)'}],{duration:230,easing:'ease-out'});
  }
  return true;
}
export function terminalView(roles, telemetry) {
  const known = typeof telemetry.robot_on === 'boolean';
  const running = known && telemetry.robot_on && telemetry.status !== 'OFF';
  const phase = known ? phaseLabels[telemetry.status] ?? 'Belum diketahui' :
    telemetry.connected && telemetry.stale ? 'Status kedaluwarsa' : 'Worker belum terhubung';
  const stage = running ? stages[telemetry.status] : null;
  const active = Object.fromEntries(Object.entries(roleIds).map(([key, ids]) =>
    [key, running && Boolean(stage) && ids.some(id => roles[id]?.active)]));
  const decision = known ? telemetry.last_decision : null;
  const events = (telemetry.events ?? []).slice(-12).reverse();
  const recentSymbols = [...new Set([...(decision?.symbol?.match(tickerSymbol) ?? []),
    ...events.flatMap(event => event.message.match(tickerSymbol) ?? [])])].slice(0, 12);
  return {known,running,phase,stage,active,decision,events,recentSymbols};
}
function paint({roles, telemetry}) {
  const {known,running,phase,stage,active,decision,events,recentSymbols} = terminalView(roles, telemetry);
  text('terminalRobot', known ? (running ? 'ON' : 'OFF') : 'Belum diketahui');
  text('terminalPhase', phase);
  text('terminalLastCoin', decision?.symbol ?? '—');
  text('terminalDecision', decision?.status ?? '—');
  text('terminalPending', telemetry.pending_entry_symbols === null || telemetry.pending_entry_symbols === undefined ? '—' :
    telemetry.pending_entry_symbols.length ? telemetry.pending_entry_symbols.join(', ') : 'Tidak ada');
  // Protection receipts are historical observations, not assurance that a position is still protected.
  const protect = [...(telemetry.protection_observations ?? [])].sort((a,b) =>
    Date.parse(b.observed_at)-Date.parse(a.observed_at))[0];
  text('terminalProtection', protect && telemetry.active_positions > 0 ?
    'Catatan: '+protect.symbol+' · '+protect.label : '—');
  for (const card of roleCards) {
    const key = card.dataset.role;
    card.dataset.active = String(active[key]);
    const status = !known ? 'Belum diketahui' : !running ? 'OFF' : active[key] ? 'Sedang bekerja'
      : roleIds[key].some(id => roles[id]?.known) ? 'Tidak aktif' : 'Belum diketahui';
    card.querySelector('[data-role-label]').textContent = status;
  }
  for (const ring of rings) ring.dataset.active = String(ring.dataset.stage === stage && (stage !== 'execution' || active.binance));
  const ticker = byId('terminalTicker');
  const changed = change(ticker, recentSymbols.join('+'), () => recentSymbols.map(symbol => {
    const chip = node('span',symbol);
    chip.className='terminal-chip';
    if (symbol === decision?.symbol) chip.setAttribute('aria-current','true');
    return chip;
  }), running, 'X');
  if (changed && ticker && recentSymbols.length && running) ticker.scrollTo?.({left:0,behavior:motion.matches?'instant':'smooth'});
  change(byId('terminalHistory'), JSON.stringify(events), () => events.length ? events.map(event => {
    const item=node('li',''), time=node('time',wibClock.format(new Date(event.at)));
    time.dateTime=event.at;
    item.append(time,node('span',event.agent+' · '+event.message));
    return item;
  }) : [node('li','Belum ada aktivitas terverifikasi.')], running);
}
createStatusController({onChange:paint});
