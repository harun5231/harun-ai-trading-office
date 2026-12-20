// Display only: consume the existing workerSnapshot bridge without new requests.
import { createStatusController } from './office3d/status-controller.js?v=2';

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
const recoveryWaits = new Set([
  'ANALYSIS_CLARIFICATION_RECOVERY_PENDING', 'ANALYSIS_RESPONSE_RECOVERY_UNVERIFIED',
  'ANALYSIS_MINI_UNKNOWN_RECOVERY_PENDING', 'ANALYSIS_CONTINUATION_REPLY_RECONCILING',
  'ANALYSIS_RESPONSE_OBSERVATION_PENDING', 'ANALYSIS_ROLLOVER_RECOVERY_PENDING'
]);
const tickerSymbol = /\b[A-Z0-9]{1,24}USDT\b/g;
const wibClock = new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta', hour:'2-digit', minute:'2-digit', second:'2-digit'});
const byId = id => document.getElementById(id);
const roleCards = [...document.querySelectorAll('.terminal-role[data-role]')];
const rings = [...document.querySelectorAll('.terminal-flow [data-stage]')];
const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
const keys = new WeakMap();
const transitions = new Set();
const metrics = [...document.querySelectorAll('.stats .stat b')];
let live = false;
function cancelTransitions() {
  for (const transition of transitions) transition.cancel();
  transitions.clear();
}
motion.addEventListener?.('change', cancelTransitions);
function arrive(element, transform, incoming = true) {
  if (!element.animate || motion.matches || document.hidden) return;
  const transition = element.animate([{transform, opacity:incoming ? 0 : 1}, {transform:'none', opacity:1}],
    {duration:380,easing:'cubic-bezier(.2,.8,.25,1)'});
  transitions.add(transition);
  transition.onfinish = transition.oncancel = () => transitions.delete(transition);
}
const text = (id,value) => {
  const node = byId(id);
  if (node && node.textContent !== value) node.textContent = value;
};
const node = (tag, value) => {
  const el = document.createElement(tag); el.textContent = value; return el;
};
// Keep the visual origin of each real chip / log entry when new events arrive.
function change(parent, ids, render, animate, axis = 'Y') {
  if (!parent) return false;
  const previous = keys.get(parent);
  if (previous?.length === ids.length && ids.every((id, i) => id === previous[i])) return false;
  const offset = axis === 'X' ? 'offsetLeft' : 'offsetTop';
  const slide = animate && !motion.matches && !document.hidden && previous;
  const origins = slide && new Map(previous.map((id, i) => [id, parent.children[i][offset]]));
  keys.set(parent, ids);
  parent.replaceChildren(...render());
  if (slide) ids.forEach((id, i) => {
    const child = parent.children[i];
    const incoming = !origins.has(id);
    const shift = incoming ? (axis === 'X' ? -child.offsetWidth : -child.offsetHeight) : origins.get(id) - child[offset];
    if (shift) arrive(child, 'translate'+axis+'('+shift+'px)', incoming);
  });
  return true;
}
export function terminalView(roles, telemetry) {
  const known = typeof telemetry.robot_on === 'boolean';
  const running = known && telemetry.robot_on && telemetry.status !== 'OFF';
  const phase = known ? phaseLabels[telemetry.status] ?? 'Belum diketahui' :
    telemetry.connected && telemetry.stale ? 'Status kedaluwarsa' : 'Worker belum terhubung';
  const stage = running && !(telemetry.analysisBlocked && telemetry.status === 'ANALYZING') ? stages[telemetry.status] : null;
  const recovering = running && !telemetry.analysisBlocked && telemetry.status === 'WAITING' && recoveryWaits.has(telemetry.waitReason);
  const active = Object.fromEntries(Object.entries(roleIds).map(([key, ids]) =>
    [key, running && (Boolean(stage) || (key === 'binance' && telemetry.status === 'POSITION_PROTECTED'))
      && ids.some(id => roles[id]?.active)]));
  const decision = known ? telemetry.last_decision : null;
  const events = (telemetry.events ?? []).slice(-12).reverse();
  const recentSymbols = [...new Set([...(decision?.symbol?.match(tickerSymbol) ?? []),
    ...events.flatMap(event => event.message.match(tickerSymbol) ?? [])])].slice(0, 12);
  return {known,running,phase,stage,active,recovering,decision,events,recentSymbols};
}
function paint({roles, telemetry}) {
  const {known,running,phase,stage,active,recovering,decision,events,recentSymbols} = terminalView(roles, telemetry);
  const wasLive = live;
  live = running && !['IDLE', 'UNKNOWN'].includes(telemetry.status);
  if (!live) cancelTransitions();
  const animate = wasLive && live && !motion.matches && !document.hidden;
  // dashboard.js paints the formatted account values immediately after publishing.
  // Slide only changed, visible numbers. Never interpolate prices or balances.
  if (animate) {
    const before = metrics.map(metric => metric.textContent);
    queueMicrotask(() => {
      if (!live) return;
      metrics.forEach((metric, i) => {
        if (before[i] !== metric.textContent && before[i] !== '—' && metric.textContent !== '—')
          arrive(metric, 'translateY(45%)');
      });
    });
  }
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
  const operator = { SCREENING:'market', ANALYZING:'neuro', VALIDATING:'risk', EXECUTING:'trading' }[telemetry.status];
  for (const ring of rings) {
    ring.dataset.active = String(ring.dataset.stage === stage && Boolean(roles[operator]?.active));
    ring.dataset.recovering = String(recovering && ring.dataset.stage === 'analysis');
  }
  const ticker = byId('terminalTicker');
  const changed = change(ticker, recentSymbols, () => recentSymbols.map(symbol => {
    const chip = node('span',symbol);
    chip.className='terminal-chip';
    if (symbol === decision?.symbol) chip.setAttribute('aria-current','true');
    return chip;
  }), animate, 'X');
  if (changed && ticker && recentSymbols.length && running) ticker.scrollTo?.({left:0,behavior:animate?'smooth':'instant'});
  change(byId('terminalHistory'), events.map(event => JSON.stringify(event)), () => events.length ? events.map(event => {
    const item=node('li',''), time=node('time',wibClock.format(new Date(event.at)));
    time.dateTime=event.at;
    item.append(time,node('span',event.agent+' · '+event.message));
    return item;
  }) : [node('li','Belum ada aktivitas terverifikasi.')], animate);
}
createStatusController({onChange:paint});
