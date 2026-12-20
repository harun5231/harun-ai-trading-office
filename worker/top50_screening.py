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
# At two entries there are no free slots. Use that otherwise idle namespace
# for one proved technical replacement. Quota still comes from the account.
RETRY_EPOCH = EPOCHS_PER_ROUND - 1
VALIDATED = frozenset(('READY_FOR_EXECUTION', 'EXECUTION_BLOCKED', 'ENTRY_PENDING',
                       'POSITION_PROTECTED', 'PROTECTION_INCOMPLETE', 'CLOSED'))
# Keep exact historical text available for already sealed native requests.
LEGACY_PROMPT = Path(__file__).with_name('top50_analysis_prompt.txt').read_text(encoding='utf8').strip()
PROMPT = """Aku berikan data chart realtime pada coin [COIN] di Binance Futures, 2 timeframe 1 jam dan 15 menit. Silahkan analisa dengan akurat dan profitable. Aku mau entry di timeframe 15 menit untuk scalping.

Tentukan!

LONG, SHORT, atau HOLD

ENTRY

Tentukan SL di luar titik invalidasi struktur pasar. Perhitungkan swing high/low, likuiditas, volatilitas, wick, dan false breakout. Hindari area yang mudah tersapu wick. Jelaskan alasan ENTRY dan letak SL secara singkat. Boleh sertakan TP sebagai rekomendasi jika tersedia.

[COIN] — Binance Futures USDT Perpetual. Lampiran: chart asli 1H/15M. Jika bahan belum terbaca, sebutkan bagian yang perlu diperbaiki.

Neurobro tentukan keputusan akhir: COIN, LONG/SHORT/HOLD, ENTRY, SL.

Isi arah LONG/SHORT dan harga aktualmu:

{"COIN":"[COIN]","ARAH":"LONG/SHORT","ENTRY":"harga","SL":"harga"}

Jika HOLD:

{"COIN":"[COIN]","ARAH":"HOLD","ENTRY":null,"SL":null}

Setelah penjelasanmu, akhiri jawaban dengan satu JSON final sesuai format yang diminta."""


# Restore only the exact earlier templates for already sealed requests.
ADVISORY_CSV_PROMPT = PROMPT.replace('Lampiran: chart asli 1H/15M.',
    'Lampiran: chart asli 1H/15M dan CSV masing-masing 200 candle tertutup.')
ENTRY_SL_PROMPT = ADVISORY_CSV_PROMPT.replace(' Boleh sertakan TP sebagai rekomendasi jika tersedia.', '')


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


def _validation_rejection(co, binding, candidate, api, historical):
    """Prove a consumed, rejected direct answer after its chart window closes.

    The generic validation code does not identify the original exception.
    Never infer a HOLD, retry the Send, or construct a plan from these rows.
    """
    import re
    import time
    from .analysis_continuation import _body
    from .analysis_response_recovery import _top50_mini_review, finite
    from .analysis_technical_settlement import _journal, _no_intent, _rank
    from .core import D, DYNAMIC_RISK_MODEL
    from .neuroapi import setup
    from .owner_source_protocol import WEBSITE_SOURCE, _instant, chart_windows_current
    from .research_provider import BROWSER_SOURCE, source_evidence

    db, op, symbol = co.db, binding['operation'], binding['symbol']
    if (candidate['plan'] is not None or api['failure_code'] != 'VALIDATION_REJECTED'
            or not _no_intent(db, op) or _journal(db, op)):
        return False
    # A closed continuation still belongs to its own recovery path.
    if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_continuation_grants'").fetchone()
            and db.execute('SELECT 1 FROM analysis_continuation_grants WHERE operation=?', (op,)).fetchone()):
        return False
    cycle = _existing(co, 'robot_cycles', 'id', binding['cycle'])
    if not cycle or cycle['state'] != 'ACTIVE':
        return False
    data = _data(co, cycle)
    if (not isinstance(data.get('seen'), list) or data['seen'].count(symbol) != 1
            or not isinstance(data.get('queue'), list) or symbol in data['queue']
            or (not historical and data['queue'])):
        return False
    checked, _, cursor = _rank(db, cycle, op, pending=not historical, outcome='VALIDATION_REJECTED')
    if checked != binding or (historical and cursor < binding['rank']):
        return False
    payload, current = _body(co.neuro, op)
    ctx = payload['context']
    source = source_evidence(db, op)
    if (current != dict(api) or not _top50_mini_review(payload) or ctx.get('symbol') != symbol
            or payload['prompt'] != prompt(symbol) or ctx.get('risk_constraints', {}).get('risk_model') != DYNAMIC_RISK_MODEL
            or source.get('source_type') != BROWSER_SOURCE
            or not re.fullmatch('[a-f0-9]{64}', str(source.get('provider_evidence_sha256')))):
        return False
    signal = setup(json.loads(api['output'], parse_float=D), symbol,
                   require_declared_rr=False, require_gross_rr=False)
    if signal.side == 'HOLD':
        return False
    receipt = _existing(co, 'research_browser_responses', 'operation', op)
    received, now = receipt['received_at'], time.time()
    charts = json.loads(receipt['chart_evidence'])
    # The same 15m and 1h pair was current at receipt. A later 15m close
    # makes it ineligible even if the original validator failure was transient.
    return (finite(api['created']) and finite(received) and finite(now)
            and 0 < api['created'] <= received <= now and received // 900 < now // 900
            and chart_windows_current(charts, int(received * 1000))
            and all(c['source'] == WEBSITE_SOURCE and c['symbol'] == symbol
                    and api['created'] - 5 <= _instant(c['captured_at']) <= received for c in charts))


def _terminal(co, binding, *, historical=False):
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
        if (candidate['status'] == 'REJECTED' and candidate['failure_code'] == 'VALIDATION_REJECTED'
                and _validation_rejection(co, binding, candidate, api, historical)):
            return 'VALIDATION_REJECTED'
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
        # A submitted LIMIT can occupy the last slot until its first review.
        # Its zero-fill cancellation may precede this rank's first advance.
        if (not historical and candidate['status'] == 'REJECTED' and candidate['failure_code'] is None
                and candidate['plan'] is not None and api['failure_code'] is None):
            from agent.native_pending_review import confirmed_cancel_result
            from .analysis_technical_settlement import _rank
            cycle = _existing(co, 'robot_cycles', 'id', binding['cycle'])
            if (cycle and cycle['state'] == 'ACTIVE' and _data(co, cycle).get('queue') == []
                    and _rank(co.db, cycle, operation, pending=True)[0] == binding
                    and confirmed_cancel_result(co, candidate)):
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
    return outcome in ('HOLD', 'RISK_REJECTED', 'VALIDATION_REJECTED') and (
        _terminal(co, binding, historical=True) == outcome)


def _fresh_analysis_due(co, binding):
    """Called only after _terminal has reverified the complete native proof."""
    from agent.neurobro_reply import author_market_hold
    from .analysis_mini_unknown_settlement import PHASE, NO_PROGRESS_PHASE
    from .analysis_technical_settlement import _journal, STATE
    op = binding['operation']
    journal = _journal(co.db, op)
    if not journal or journal['phase'] not in (PHASE, NO_PROGRESS_PHASE):
        return False
    proof = json.loads(journal['proof'])
    # Two passive observations have already proved no further Send, an
    # expired answer and at least one new 15m interval. Never replay a setup.
    if (_existing(co, 'api_requests', 'operation', op)['state'] != STATE
            or proof['browser_continuation'] != 'NOT_SENT'
            or proof['first_return']['recorded_at'] // 900 >= journal['created'] // 900
            or not _settled(co, binding, 'TECHNICAL_NOEXEC')):
        raise Review('TOP50_TECHNICAL_NOEXEC_UNVERIFIED')
    reply = proof['latest']['envelope']['observation']['rows'][-1]['text']
    return not author_market_hold(reply, binding['symbol'], readable_hold_caveats=True)


def _retry_source(co, context, binding, *, historical=False):
    """The third numeric epoch cannot start a normal analysis at full quota."""
    cycle = binding['cycle']
    retries = context.get('technical_retries', {})
    if not isinstance(retries, dict):
        raise Review('TOP50_BINDING_UNVERIFIED')
    original = retries.get(binding['operation'])
    epoch = int(cycle.rsplit(':', 1)[1])
    if epoch % EPOCHS_PER_ROUND != RETRY_EPOCH:
        if original is not None:
            raise Review('TOP50_BINDING_UNVERIFIED')
        return None
    prior_cycles = (binding['day'] + ':robot-v9:' + str(i) for i in range(epoch - RETRY_EPOCH, epoch))
    if not any(original == dict(binding, cycle=c, operation=_operation(c, binding['symbol']))
               for c in prior_cycles):
        raise Review('TOP50_BINDING_UNVERIFIED')
    if historical:
        if not _settled(co, original, 'TECHNICAL_NOEXEC'):
            raise Review('TOP50_TECHNICAL_NOEXEC_UNVERIFIED')
        return original
    from .analysis_technical_settlement import technical_terminal_outcome
    if (technical_terminal_outcome(co.neuro, original) is not None
            or not _fresh_analysis_due(co, original)):
        raise Review('TOP50_TECHNICAL_NOEXEC_UNVERIFIED')
    return original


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
                completed_rounds=[*context.get('completed_rounds', []), closed],
                technical_retries=context.get('technical_retries', {}))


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
    retry = None
    if binding:
        cycle = binding['cycle']
        if (_round_view(context, cycle) is not context or binding != {
                'cycle':cycle,'day':today,'rank':rank,'symbol':symbol,'sha':snap['sha'],
                'operation':_operation(cycle,symbol)}):
            raise Review('TOP50_BINDING_UNVERIFIED')
        source = _retry_source(co, context, binding)
        outcome = _terminal(co,binding)
        if outcome:
            if not co.allowed(today):
                return co.store.report('WAITING', account, wait_reason=co.pause_reason())
            if not source and outcome == 'TECHNICAL_NOEXEC' and _fresh_analysis_due(co, binding):
                retry = binding
            else:
                _advance(co,anchor,data,context,rank,outcome)
                deferred = source and outcome in ('TECHNICAL_NOEXEC', 'UNKNOWN_NOEXEC')
                return co.store.report('WAITING',account,wait_reason=(
                    'TOP50_TECHNICAL_RETRY_DEFERRED' if deferred else 'TOP50_RANK_COMPLETE'))
    if binding and not retry:
        row = _existing(co,'robot_cycles','id',cycle)
        selected = _data(co,row) if row else {}
        if selected.get('queue') != [symbol] or selected.get('top50_rank') != binding:
            return co.store.report('WAITING',account,wait_reason='TOP50_ANALYSIS_NEEDS_REVIEW')
        if symbol in co.exposed_symbols(account):
            return co.store.report('WAITING',account,wait_reason='TOP50_BOUND_SYMBOL_EXPOSED')
        if source and co.store.entries(today) >= RETRY_EPOCH:
            return co.store.report('WAITING',account,wait_reason='ROBOT_CAPACITY_FULL')
        return co.analyze(cycle,selected,symbol,account,today)
    if not co.allowed(today):
        return co.store.report('WAITING', account, wait_reason=co.pause_reason())
    exposed = co.exposed_symbols(account)
    reservations = {r['symbol'] for r in co.db.execute(
        "SELECT symbol FROM robot_candidates WHERE status IN ('READY_FOR_EXECUTION','EXECUTION_BLOCKED')")}
    if len(reservations-exposed) >= available:
        return co.store.report('WAITING',account,wait_reason='ROBOT_CAPACITY_FULL')
    if symbol in exposed or symbol in reservations:
        _advance(co,anchor,data,context,rank,'TECHNICAL_NOEXEC' if retry else 'EXPOSED')
        return co.store.report('WAITING',account,wait_reason='TOP50_SYMBOL_EXPOSED')
    entries = co.store.entries(today)
    if entries >= RETRY_EPOCH:
        return co.store.report('WAITING',account,wait_reason='ROBOT_CAPACITY_FULL')
    epoch = _epoch(context, RETRY_EPOCH if retry else entries)
    cycle = today+':robot-v9:'+str(epoch)
    op = _operation(cycle,symbol)
    # Exempt only this exact rank's archived operations. An unbound legacy
    # request or any operation of the current pass still owns its symbol.
    archived = set()
    for prior in context.get('completed_rounds', []):
        previous = prior['bindings'].get(str(rank))
        if previous:
            archived.add(previous['operation'])
            first = _retry_source(co, context, previous, historical=True)
            if first:
                archived.add(first['operation'])
    if retry:
        archived.add(retry['operation'])
    if op in archived:
        raise Review('TOP50_BINDING_UNVERIFIED')
    if any(previous not in archived and _known(co, previous)
           for previous in (_operation(old['id'],symbol) for old in rows)):
        if retry:
            raise Review('TOP50_BINDING_UNVERIFIED')
        _advance(co,anchor,data,context,rank,'LEGACY_OPERATION_EXISTS')
        return co.store.report('WAITING',account,wait_reason='TOP50_LEGACY_OPERATION')
    row = _existing(co,'robot_cycles','id',cycle)
    if row and row['state']=='NEEDS_REVIEW':
        return co.store.report('WAITING',account,wait_reason='TOP50_ANALYSIS_NEEDS_REVIEW')
    binding = dict(cycle=cycle,day=today,rank=rank,symbol=symbol,sha=snap['sha'],operation=op)
    if retry:
        context.setdefault('technical_retries', {})[op] = retry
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
        if retry and (_known(co, op) or _terminal(co, retry) != 'TECHNICAL_NOEXEC'):
            raise Review('TOP50_TECHNICAL_NOEXEC_UNVERIFIED')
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
    if retry:
        # A later tick rechecks account, day and exposure and captures both
        # charts afresh. Crash recovery sees this exact binding, never a resend.
        return co.store.report('WAITING',account,wait_reason='TOP50_FRESH_ANALYSIS_PENDING')
    return co.analyze(cycle,selected,symbol,account,today)
