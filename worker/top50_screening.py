"""Daily selection for the native coordinator. No order, model, or browser API."""
from datetime import datetime, timezone
import json
from pathlib import Path

from .core import Review
from .futures_top50 import WIDTH, freeze_snapshot, trading_day, verify_snapshot
from .research_guard import ResearchReadPaused
from .robot_provenance import VERSION

MODE = 'TOP50_V1'
# Numeric cycle IDs are part of the native request, browser and recovery
# protocol. Reserve the existing entry epochs 0, 1 and 2 for each pass.
# Only the existing entry receipts and exposure determine available slots.
EPOCHS_PER_ROUND = 3
VALIDATED = frozenset(('READY_FOR_EXECUTION', 'EXECUTION_BLOCKED', 'ENTRY_PENDING',
                       'POSITION_PROTECTED', 'PROTECTION_INCOMPLETE', 'CLOSED'))
# Keep exact historical text available for already sealed native requests.
LEGACY_PROMPT = Path(__file__).with_name('top50_analysis_prompt.txt').read_text(encoding='utf8').strip()
PROMPT = """Aku berikan data chart realtime pada coin [COIN] di Binance Futures, 2 timeframe 1 jam dan 15 menit. Silahkan analisa dengan akurat dan profitable. Aku mau entry di timeframe 15 menit untuk scalping.

Tentukan!

LONG, SHORT, atau HOLD

ENTRY

Tentukan SL di luar titik invalidasi struktur pasar. Perhitungkan swing high/low, likuiditas, volatilitas, wick, dan false breakout. Hindari area yang mudah tersapu wick. Jelaskan alasan ENTRY dan letak SL secara singkat. Boleh sertakan TP sebagai rekomendasi jika tersedia.

[COIN] — Binance Futures USDT Perpetual. Lampiran: chart asli 1H/15M dan CSV masing-masing 200 candle tertutup. Jika bahan belum terbaca, sebutkan bagian yang perlu diperbaiki.

Neurobro tentukan keputusan akhir: COIN, LONG/SHORT/HOLD, ENTRY, SL.

Isi arah LONG/SHORT dan harga aktualmu:

{"COIN":"[COIN]","ARAH":"LONG/SHORT","ENTRY":"harga","SL":"harga"}

Jika HOLD:

{"COIN":"[COIN]","ARAH":"HOLD","ENTRY":null,"SL":null}

Setelah penjelasanmu, akhiri jawaban dengan satu JSON final sesuai format yang diminta."""


# Rebuild the exact previous template only for already sealed requests.
ENTRY_SL_PROMPT = PROMPT.replace(' Boleh sertakan TP sebagai rekomendasi jika tersedia.', '')


def prompt(symbol):
    return PROMPT.replace('[COIN]', symbol)


def instant():
    return datetime.now(timezone.utc)


def _operation(cycle, symbol):
    return cycle + ':' + VERSION + ':' + symbol


def _epoch(context, entries):
    prior = context.get('completed_rounds', [])
    if type(prior) is not list or type(entries) is not int or not 0 <= entries < EPOCHS_PER_ROUND:
        raise Review('TOP50_CURSOR_UNVERIFIED')
    return len(prior) * EPOCHS_PER_ROUND + entries


def _round_view(context, cycle):
    """Resolve historical receipts by their original numeric cycle, never just rank."""
    day = context['snapshot']['day']
    prefix = day + ':robot-v9:'
    suffix = cycle.removeprefix(prefix)
    if (not cycle.startswith(prefix) or not suffix.isascii() or not suffix.isdecimal()
            or len(suffix) > 12 or suffix != str(int(suffix))):
        raise Review('TOP50_BINDING_UNVERIFIED')
    index = int(suffix) // EPOCHS_PER_ROUND
    prior = context.get('completed_rounds', [])
    if type(prior) is not list or index > len(prior):
        raise Review('TOP50_BINDING_UNVERIFIED')
    if index == len(prior):
        return context
    closed = prior[index]
    if not isinstance(closed, dict) or set(closed) != {'bindings', 'outcomes'}:
        raise Review('TOP50_CURSOR_UNVERIFIED')
    return dict(mode=MODE, snapshot=context['snapshot'], next_idx=WIDTH, **closed)


def ranked_operation(data, operation, symbol):
    marker = data.get('top50_rank')
    return isinstance(marker, dict) and marker.get('operation') == operation and marker.get('symbol') == symbol


def ranked_candidate(co, candidate):
    day = candidate['cycle'].split(':',1)[0]
    rows = _rows(co,day)
    if not rows:
        return False
    top = _data(co,rows[0]).get('top50_day')
    if not top:
        return False
    snap = verify_snapshot(top['snapshot'],day)
    for key, marker in _round_view(top, candidate['cycle'])['bindings'].items():
        rank = int(key)
        if not 1 <= rank <= WIDTH:
            raise Review('TOP50_BINDING_UNVERIFIED')
        symbol = snap['ranking'][rank-1][0]
        if marker.get('operation') == candidate['id']:
            return marker == dict(cycle=candidate['cycle'],day=day,rank=rank,symbol=symbol,
                sha=snap['sha'],operation=_operation(candidate['cycle'],symbol)) and symbol==candidate['symbol']
    return False


def _data(co, row):
    return json.loads(row['data'])


def _rows(co, today):
    return list(co.db.execute('SELECT * FROM robot_cycles WHERE day=? ORDER BY entry_epoch,rowid', (today,)))


def _write(co, row, data):
    co.save_cycle(row['id'], data, row['state'])


def _existing(co, table, key, value):
    return co.db.execute(f'SELECT * FROM {table} WHERE {key}=?', (value,)).fetchone()


def _terminal(co, binding):
    from .analysis_response_recovery import TERMINAL, UNKNOWN_TERMINAL, ranked_nonexecution
    operation = binding['operation']
    candidate = _existing(co, 'robot_candidates', 'id', operation)
    job = _existing(co, 'robot_jobs', 'operation', operation)
    api = _existing(co, 'api_requests', 'operation', operation)
    if any(x and x['symbol'] != binding['symbol'] for x in (candidate, job)):
        raise Review('TOP50_BINDING_UNVERIFIED')
    if candidate and candidate['cycle'] != binding['cycle'] or job and (
            job['cycle'] != binding['cycle'] or job['kind'] != 'ANALYSIS'):
        raise Review('TOP50_BINDING_UNVERIFIED')
    if api and (api['state'] in (TERMINAL, UNKNOWN_TERMINAL) or (
            api['state']=='COMPLETE' and candidate and candidate['failure_code']=='STALE_MARKET_CONTEXT')):
        return ranked_nonexecution(co.neuro, binding, candidate, api)
    if api and api['state'] == 'ANALYSIS_TECHNICAL_CONTINUATION_NOEXEC':
        from .analysis_technical_settlement import STATE, technical_terminal_outcome
        if api['state'] != STATE:
            raise Review('TOP50_TECHNICAL_NOEXEC_UNVERIFIED')
        outcome = technical_terminal_outcome(co.neuro, binding)
        if outcome is None:
            raise Review('TOP50_TECHNICAL_NOEXEC_UNVERIFIED')
        return outcome
    if api and api['state']=='ANALYSIS_CONTINUATION_UNKNOWN_EXPIRED_NOEXEC':
        from .analysis_unknown_settlement import STATE, unknown_expiry_outcome
        if api['state']!=STATE:
            raise Review('TOP50_UNKNOWN_NOEXEC_UNVERIFIED')
        outcome=unknown_expiry_outcome(co.neuro,binding)
        if outcome is None:
            raise Review('TOP50_UNKNOWN_NOEXEC_UNVERIFIED')
        return outcome
    if (candidate and job and api and job['state'] == api['state'] == 'COMPLETE'):
        if (candidate['status']=='REJECTED' and candidate['failure_code'] in {
                'INVALID_RISK_REWARD','RISK_REWARD_BELOW_2','NET_RISK_REWARD_BELOW_2',
                'NO_LEGAL_NET_RR_TP','NO_LEGAL_MAX_RISK_QUANTITY','NET_RISK_REWARD_NOT_TARGET_2'}
                and not _existing(co,'order_intents','candidate_id',operation)):
            return 'RISK_REJECTED'
        if candidate['status'] == 'HOLD':
            if _existing(co, 'order_intents', 'candidate_id', operation):
                raise Review('TOP50_ORDER_INTENT_UNEXPECTED')
            return 'HOLD'
        if candidate['status'] in VALIDATED:
            return 'SETUP_VALIDATED'
    if (candidate and not job and not api and candidate['status'] == 'REJECTED'
            and candidate['failure_code'] == 'INVALID_SCREENING_SYMBOL'):
        return 'NOT_TRADABLE'
    return None


def _advance(co, anchor, data, context, rank, outcome):
    context['outcomes'][str(rank)] = outcome
    context['next_idx'] = rank
    _write(co, anchor, data)


def _known(co, op):
    return any(_existing(co, t, k, op) for t, k in (
        ('api_requests', 'operation'), ('robot_jobs', 'operation'),
        ('robot_candidates', 'id'), ('order_intents', 'candidate_id')))


def _settled(co, binding, outcome):
    """Check terminal records without re-running any old recovery or analysis."""
    from .analysis_continuation import active_grant
    from .analysis_response_recovery import TERMINAL, UNKNOWN_TERMINAL
    from .analysis_technical_settlement import STATE as technical
    from .analysis_unknown_settlement import STATE as expired
    op = binding['operation']
    if active_grant(co.db, op) is not None:
        return False
    job = _existing(co, 'robot_jobs', 'operation', op)
    api = _existing(co, 'api_requests', 'operation', op)
    candidate = _existing(co, 'robot_candidates', 'id', op)
    if any(row and (row['cycle'], row['symbol']) != (binding['cycle'], binding['symbol'])
           for row in (candidate, job)):
        return False
    if outcome != 'SETUP_VALIDATED' and _existing(co, 'order_intents', 'candidate_id', op):
        return False
    if outcome == 'NOT_TRADABLE':
        return not job and not api and candidate and candidate['status'] == 'REJECTED' and (
            candidate['failure_code'] == 'INVALID_SCREENING_SYMBOL')
    if not job or not api or job['kind'] != 'ANALYSIS':
        return False
    states = (job['state'], api['state'])
    if outcome in ('TECHNICAL_NOEXEC', 'UNKNOWN_NOEXEC'):
        if candidate and (candidate['status'] != 'REJECTED' or candidate['plan'] is not None):
            return False
        if outcome == 'UNKNOWN_NOEXEC':
            return states[0] == 'REQUEST_REJECTED' and states[1] in (UNKNOWN_TERMINAL, expired)
        return states in (('REQUEST_REJECTED', technical), (TERMINAL, TERMINAL)) or (
            states == ('COMPLETE', 'COMPLETE') and candidate and candidate['failure_code'] == 'STALE_MARKET_CONTEXT')
    if states != ('COMPLETE', 'COMPLETE') or not candidate:
        return False
    if outcome == 'SETUP_VALIDATED':
        # A validated intent can subsequently have filled, closed or been
        # cancelled. The normal execution and ownership checks still run.
        return candidate['status'] in VALIDATED or candidate['status'] == 'REJECTED'
    return outcome in ('HOLD', 'RISK_REJECTED') and _terminal(co, binding) == outcome


def _next_round(co, context, snap):
    """Build a fresh cursor over the frozen WIB list. Publish it with rank 1."""
    keys = {str(rank) for rank in range(1, WIDTH + 1)}
    if (context['next_idx'] != WIDTH or set(context['outcomes']) != keys
            or not set(context['bindings']) <= keys):
        raise Review('TOP50_CURSOR_UNVERIFIED')
    for key, outcome in context['outcomes'].items():
        if key not in context['bindings'] and outcome in ('EXPOSED', 'LEGACY_OPERATION_EXISTS'):
            continue
        binding = context['bindings'].get(key)
        rank = int(key)
        symbol = snap['ranking'][rank-1][0]
        cycle = binding.get('cycle') if isinstance(binding, dict) else None
        if (not isinstance(cycle, str) or _round_view(context, cycle) is not context
                or binding != dict(cycle=cycle, day=snap['day'], rank=rank, symbol=symbol,
                                   sha=snap['sha'], operation=_operation(cycle, symbol))
                or not _settled(co, binding, outcome)):
            raise Review('TOP50_BINDING_UNVERIFIED')
    closed = dict(bindings=context['bindings'], outcomes=context['outcomes'])
    return dict(mode=MODE, snapshot=snap, next_idx=0, bindings={}, outcomes={},
                completed_rounds=[*context.get('completed_rounds', []), closed])


def _drain_cached(co, today, account):
    # Only use paid, locally COMPLETE, hash-checked records. No legacy sends.
    jobs = co.db.execute("""SELECT j.* FROM robot_jobs j JOIN api_requests a
        ON a.operation=j.operation JOIN robot_cycles c ON c.id=j.cycle
        WHERE j.state='PENDING' AND a.state='COMPLETE' AND c.day=?
        ORDER BY j.rowid""", (today,))
    for job in jobs:
        row, data = co.research_job(job)
        if job['kind'] == 'SCREENING':
            return co.screen(row['id'], data, int(job['operation'].rsplit(':',1)[1]),
                             account, today, data['screen']==-1)
        if job['kind'] == 'ANALYSIS' and not data.get('top50_rank'):
            return co.analyze(row['id'], data, job['symbol'], account, today)
    return None


def step(co, today, account, available):
    if not co.allowed(today):
        return co.store.report('WAITING', account, wait_reason=co.pause_reason())
    if available <= 0:
        return co.store.report('WAITING', account, wait_reason='ROBOT_CAPACITY_FULL')
    drained = _drain_cached(co, today, account)
    if drained is not None:
        return drained
    rows = _rows(co, today)
    anchor = rows[0] if rows else None
    data = _data(co, anchor) if anchor else {}
    context = data.get('top50_day')
    if context is None:
        try:
            catalog = co.market.catalog()
            tickers = co.market.get('ticker/24hr')
            captured = instant()
            if trading_day(captured) != today or not co.allowed(today):
                return co.store.report('WAITING', account, wait_reason='TOP50_ROLLOVER')
            snap = freeze_snapshot(captured, {'symbols': list(catalog.values())}, tickers,
                                   checked_at=instant())
        except ResearchReadPaused:
            raise
        except (Review, ValueError, TypeError, KeyError, AttributeError):
            return co.store.report('WAITING', account, wait_reason='TOP50_MARKET_DATA_UNAVAILABLE')
        if not co.allowed(today):
            return co.store.report('WAITING', account, wait_reason=co.pause_reason())
        context = dict(mode=MODE,snapshot=snap,next_idx=0,bindings={},outcomes={})
        data['top50_day'] = context
        if anchor:
            _write(co, anchor, data)
            anchor = _existing(co, 'robot_cycles', 'id', anchor['id'])
        else:
            epoch = co.store.entries(today)
            cycle = today + ':robot-v9:' + str(epoch)
            data.update(target=available, queue=[], seen=[], screen=-1, replacements=0, round_symbols=[])
            co.db.execute('INSERT INTO robot_cycles VALUES(?,?,?,?,?)',
                          (cycle,today,epoch,'ACTIVE',json.dumps(data)))
            anchor = _rows(co,today)[0]
    snap = verify_snapshot(context['snapshot'], today)
    idx = context['next_idx']
    if (context['mode'] != MODE or type(idx) is not int or not 0 <= idx <= WIDTH
            or set(context['outcomes']) != {str(i) for i in range(1, idx+1)}):
        raise Review('TOP50_CURSOR_UNVERIFIED')
    if idx == WIDTH:
        context = _next_round(co, context, snap)
        data['top50_day'] = context
        idx = 0
    rank = idx+1
    symbol = snap['ranking'][idx][0]
    binding = context['bindings'].get(str(rank))
    if binding:
        cycle = binding['cycle']
        if (_round_view(context, cycle) is not context or binding != {
                'cycle':cycle,'day':today,'rank':rank,'symbol':symbol,'sha':snap['sha'],
                'operation':_operation(cycle,symbol)}):
            raise Review('TOP50_BINDING_UNVERIFIED')
        outcome = _terminal(co,binding)
        if outcome:
            if not co.allowed(today):
                return co.store.report('WAITING', account, wait_reason=co.pause_reason())
            _advance(co,anchor,data,context,rank,outcome)
            return co.store.report('WAITING',account,wait_reason='TOP50_RANK_COMPLETE')
        row = _existing(co,'robot_cycles','id',cycle)
        selected = _data(co,row) if row else {}
        if selected.get('queue') != [symbol] or selected.get('top50_rank') != binding:
            return co.store.report('WAITING',account,wait_reason='TOP50_ANALYSIS_NEEDS_REVIEW')
        if symbol in co.exposed_symbols(account):
            return co.store.report('WAITING',account,wait_reason='TOP50_BOUND_SYMBOL_EXPOSED')
        return co.analyze(cycle,selected,symbol,account,today)
    if not co.allowed(today):
        return co.store.report('WAITING', account, wait_reason=co.pause_reason())
    exposed = co.exposed_symbols(account)
    reservations = {r['symbol'] for r in co.db.execute(
        "SELECT symbol FROM robot_candidates WHERE status IN ('READY_FOR_EXECUTION','EXECUTION_BLOCKED')")}
    if len(reservations-exposed) >= available:
        return co.store.report('WAITING',account,wait_reason='ROBOT_CAPACITY_FULL')
    if symbol in exposed or symbol in reservations:
        _advance(co,anchor,data,context,rank,'EXPOSED')
        return co.store.report('WAITING',account,wait_reason='TOP50_SYMBOL_EXPOSED')
    epoch = _epoch(context, co.store.entries(today))
    cycle = today+':robot-v9:'+str(epoch)
    op = _operation(cycle,symbol)
    # Exempt only this exact rank's archived operations. An unbound legacy
    # request or any operation of the current pass still owns its symbol.
    archived = {r['bindings'][str(rank)]['operation'] for r in context.get('completed_rounds', [])
                if str(rank) in r['bindings']}
    if op in archived:
        raise Review('TOP50_BINDING_UNVERIFIED')
    if any(previous not in archived and _known(co, previous)
           for previous in (_operation(old['id'],symbol) for old in rows)):
        _advance(co,anchor,data,context,rank,'LEGACY_OPERATION_EXISTS')
        return co.store.report('WAITING',account,wait_reason='TOP50_LEGACY_OPERATION')
    row = _existing(co,'robot_cycles','id',cycle)
    if row and row['state']=='NEEDS_REVIEW':
        return co.store.report('WAITING',account,wait_reason='TOP50_ANALYSIS_NEEDS_REVIEW')
    binding = dict(cycle=cycle,day=today,rank=rank,symbol=symbol,sha=snap['sha'],operation=op)
    context['bindings'][str(rank)] = binding
    selected = data if cycle==anchor['id'] else (_data(co,row) if row else dict(
        target=available,seen=[],screen=-1,replacements=0,round_symbols=[]))
    selected['queue']=[symbol]
    selected['top50_rank']=binding
    co.db.execute('BEGIN IMMEDIATE')
    try:
        if not co.allowed(today):
            co.db.execute('ROLLBACK')
            return co.store.report('WAITING',account,wait_reason=co.pause_reason())
        if _existing(co, 'robot_cycles', 'id', anchor['id'])['data'] != anchor['data']:
            raise Review('TOP50_CURSOR_UNVERIFIED')
        if cycle != anchor['id']:
            _write(co,anchor,data)
        if row:
            co.save_cycle(cycle,selected)
        else:
            co.db.execute('INSERT INTO robot_cycles VALUES(?,?,?,?,?)',
                          (cycle,today,epoch,'ACTIVE',json.dumps(selected)))
        co.db.execute('COMMIT')
    except BaseException:
        if co.db.in_transaction:
            co.db.execute('ROLLBACK')
        raise
    return co.analyze(cycle,selected,symbol,account,today)
