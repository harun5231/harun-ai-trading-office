"""Render chart-only WEB messages and verify internal legacy candle evidence.

Native request context, screenshots, provenance and risk calculations remain
with their owners. CSV reconstruction is reserved for archived evidence.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import re

from .llm import validated_market_context, web_prompt_allowed
from .native_market_context import convert_native_market_context
from .neurobro_reply import screening_json_contract, screening_public_exclusions_valid


TIMEFRAMES = ('15m', '1h')
CSV_COLUMNS = ('open_time_utc_ms', 'open', 'high', 'low', 'close', 'volume', 'close_time_utc_ms')
CONTEXT_SEPARATOR = '\n\nCONTEXT_JSON:\n'
SCHEMA_SEPARATOR = '\n\nOUTPUT_JSON_SCHEMA:\n'
MAX_PROMPT_BYTES = 384 * 1024
FINAL_JSON_REQUEST_ENDING = (
    'Setelah penjelasanmu, akhiri jawaban dengan satu JSON final sesuai format yang diminta.')


TOP50_OWNER_PROMPT_SHA256 = "c56acdf2816e9aced208b7d29ab636b95389db7be00a1bf6abe9122e598aa231"

def _owner_top50(payload):
    from .neurobro_reply import _is_top50_analysis
    return _is_top50_analysis(payload)


def _pending_contract(symbol):
    return ('Untuk coin/order ini, pilih satu KEPUTUSAN TAHAN atau BATALKAN. Format: '
        + json.dumps({'COIN': symbol, 'KEPUTUSAN': 'TAHAN/BATALKAN'}, separators=(',', ':')) + '.')


def _pending_time(payload):
    """Only the native pending LIMIT review has these fields and operation binding."""
    context = payload.get('context')
    if type(context) is not dict or context.get('material_contract') != 'OWNER_MATERIALS_V4':
        return None
    from .native_pending_protocol import dialogue_phase_for_payload
    required = payload.get('output_schema', {}).get('required')
    if required != ['symbol', 'order_ref', 'decision'] or dialogue_phase_for_payload(payload, required) != 'PENDING_REVIEW':
        return None
    server = context.get('server_time')
    _need(type(server) is int and 0 < server <= 10**16
          and payload.get('marker') == 'HARUN_' + _sha(payload['operation'].encode())[:32])
    stamp = datetime.fromtimestamp(server // 1000, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    return f'Waktu data: {stamp}.{server % 1000:03d} UTC.'


def chart_footer(symbol, *, legacy=False):
    """Use the old footer only to recognize an already recorded message."""
    material = 'chart asli 1H/15M' + (' dan CSV masing-masing 200 candle tertutup' if legacy else '')
    return (f'{symbol} — Binance Futures USDT Perpetual. Lampiran: {material}. '
            'Jika bahan belum terbaca, sebutkan bagian yang perlu diperbaiki.')


def chart_only_question(question):
    """Project a stale file request only at the outbound boundary.

    Keep the model receipt unchanged and ask about the available charts,
    without claiming that an unavailable file or an answer was received.
    """
    if type(question) is str and re.search(r'\bcsv\b', question, re.I):
        return ('Gunakan hanya chart 1H dan 15M untuk penilaian ini. '
                'Jika salah satu chart belum terbaca, sebutkan bagian yang perlu diperbaiki.')
    return question


def dated_pending_prompt(text, payload=None):
    """Check the private digest separately when reading an archived room."""
    if type(text) is not str or not text.endswith(FINAL_JSON_REQUEST_ENDING):
        return False
    match = re.search(r'\n\n([A-Z0-9]{1,18}USDT) — Binance Futures USDT Perpetual\. '
        r'Lampiran: chart asli 1H/15M(?: dan CSV masing-masing 200 candle tertutup)?\. '
        r'Jika bahan belum terbaca, sebutkan bagian yang perlu diperbaiki\.\n\n'
        r'(Waktu data: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} UTC\.)\n\n', text)
    if not match or text[match.end():] != _pending_contract(match[1]) + '\n' + FINAL_JSON_REQUEST_ENDING:
        return False
    if re.search(r'(?i)HARUN_|(?:acuan|referensi)\s+percakapan|\b1\s*[:/]\s*2\b', text):
        return False
    return payload is None or (match[2] == _pending_time(payload) and match[1] == payload['context']['symbol'])


def final_json_prompt(payload, rendered, *, entry_sl_followup=False, advisory_followup=False):
    """Add the public phase contract only at a NEW rendered-send boundary.

    Do not call this while reading an old render receipt. The legacy native
    renderer and persisted request remain byte-identical; the caller archives
    the returned WEB text before its one authorized Send.
    """
    _need(type(payload) is dict and type(rendered) is str and bool(rendered))
    required = payload.get('output_schema', {}).get('required')
    _need(type(required) is list and all(type(name) is str for name in required))
    fields = set(required)
    if {'symbol','side'} <= fields and _owner_top50(payload):
        marker = payload.get('marker')
        from .neurobro_reply import advisory_analysis, public_analysis_prompt
        if advisory_analysis(payload):
            result = public_analysis_prompt(payload)
            _need(rendered == result or rendered.count(marker) == 1)
        else:
            _need(type(marker) is str and marker and '\n' not in marker and rendered.count(marker)==1)
            result = 'Acuan percakapan: ' + marker + '\n\n' + payload['prompt']
        _need(len(result.encode('utf-8')) <= MAX_PROMPT_BYTES and web_prompt_allowed(result))
        return result
    context = payload.get('context') or {}
    _need(type(context) is dict)
    if fields == {'symbols'}:
        limits = payload.get('output_schema', {}).get('properties', {}).get('symbols', {})
        count = context.get('requested_count')
        _need(count is None or type(count) is int and count in (1, 2))
        minimum, maximum = limits.get('minItems'), limits.get('maxItems')
        if minimum is not None or maximum is not None:
            _need(type(minimum) is int and type(maximum) is int and minimum == maximum
                and minimum in (1, 2) and (count is None or count == minimum))
            count = minimum
        _need(count is None or type(count) is int and count in (1, 2))
        contract = screening_json_contract(count, public_scope='public_excluded_symbols' in context)
    elif fields == {'symbol', 'order_ref', 'decision'} or {'symbol', 'side'} <= fields:
        symbol = context.get('symbol')
        _need(symbol is None or type(symbol) is str and re.fullmatch(r'[A-Z0-9]{1,24}USDT', symbol))
        symbol = symbol or 'SIMBOL_USDT'
        if fields == {'symbol', 'order_ref', 'decision'}:
            contract = _pending_contract(symbol)
            stamp = _pending_time(payload)
            if stamp:
                if dated_pending_prompt(rendered, payload):
                    return rendered
                summary = compact_summary(payload)
                _need(rendered.endswith(summary) and rendered.count(payload['marker']) == 1)
                rendered = rendered[:-len(summary)] + stamp
        elif entry_sl_followup:
            # The native formatter sees only the clarification, not the original
            # template. Replace just its deterministic legacy summary.
            old_summary = compact_summary(payload)
            if rendered.endswith(old_summary):
                rendered = rendered[:-len(old_summary)]
                if not advisory_followup:
                    rendered += 'Acuan percakapan: ' + payload['marker']
            if advisory_followup:
                _need(not re.search(r'(?i)HARUN_|(?:acuan|referensi)\s+percakapan|\b1\s*[:/]\s*2\b', rendered))
                # Ask for the same four fields without putting a decision
                # in the analyst's mouth. Historical posted text is immutable.
                contract = (f'Gunakan kunci COIN ("{symbol}"), ARAH, ENTRY, SL. '
                            'Isi keputusanmu sendiri dan gunakan null untuk harga yang tidak berlaku.')
            else:
                contract = ('Isi arah LONG/SHORT dan harga aktualmu: '
                    + json.dumps({'COIN': symbol, 'ARAH': 'LONG/SHORT', 'ENTRY': 'harga',
                        'SL': 'harga'}, separators=(',', ':'))
                    + '. Jika HOLD: ' + json.dumps({'COIN': symbol, 'ARAH': 'HOLD',
                        'ENTRY': None, 'SL': None}, separators=(',', ':')) + '.')
        else:
            contract = ('Isi arah LONG/SHORT dan harga aktualmu: '
                + json.dumps({'COIN': symbol, 'ARAH': 'LONG/SHORT', 'ENTRY': 'harga',
                    'TP': 'harga', 'SL': 'harga'}, separators=(',', ':'))
                + '. Jika HOLD: ' + json.dumps({'COIN': symbol, 'ARAH': 'HOLD',
                    'ENTRY': None, 'TP': None, 'SL': None}, separators=(',', ':')) + '.')
    else:
        return rendered  # Historical evaluation keeps its distinct protocol.
    suffix = contract + '\n' + FINAL_JSON_REQUEST_ENDING
    result = rendered if rendered.endswith(suffix) else rendered.rstrip() + '\n\n' + suffix
    if fields == {'symbol', 'order_ref', 'decision'} and stamp:
        if not dated_pending_prompt(result, payload):
            # A composed draft can contain a private reference or an RR reminder.
            # Replace only its prose, before archival. Never repair a different
            # symbol, missing attachments, stale receipt or malformed footer.
            footer = '\n\n' + chart_footer(symbol) + '\n\n' + stamp
            source = payload.get('prompt')
            _need(rendered.endswith(footer) and type(source) is str and source.strip()
                  and source != rendered[:-len(footer)] and web_prompt_allowed(source)
                  and chart_only_question(source) == source and symbol in source
                  and not source.endswith(FINAL_JSON_REQUEST_ENDING))
            result = source + footer + '\n\n' + suffix
            _need(dated_pending_prompt(result, payload))
    marker = payload.get('marker')
    _need(len(result.encode('utf-8')) <= MAX_PROMPT_BYTES and web_prompt_allowed(result)
        and (type(marker) is not str or result.count(marker) == rendered.count(marker)))
    return result


def _need(value):
    if not value:
        raise ValueError('NATIVE_DATA_FILES_UNVERIFIED')


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def prepare_data_files(projected_context, *, now=None):
    """Return two buffers and receipts from the existing 400-candle validator.

    Historical receipts retain the hashes of the exact bytes previously sent.
    New chart messages never hand these buffers to the browser.
    """
    context = validated_market_context(projected_context, now=now)
    files = []
    for timeframe in TIMEFRAMES:
        rows = context['candles'][timeframe]
        # The shared validator above checks counts, cutoff, sequence, values,
        # running-bar separation, and both source candle digests.
        _need(len(rows) == 200)
        stream = io.StringIO(newline='')
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(CSV_COLUMNS)
        for row in rows:
            writer.writerow((row['open_time'], row['open'], row['high'], row['low'],
                             row['close'], row['volume'], row['close_time']))
        raw = stream.getvalue().encode('utf-8')
        digest = _sha(raw)
        symbol = context['symbol']
        files.append({'name': f'{symbol}_{timeframe}_200_closed_{digest[:8]}.csv',
            'mimeType': 'text/csv', 'buffer': raw, 'sha256': digest,
            'symbol': symbol, 'timeframe': timeframe, 'closed_count': 200,
            'source_candles_sha256': context['provenance']['candles_sha256'],
            'series_sha256': _sha(_canonical(rows)), 'timestamp_unit': 'UNIX_MILLISECONDS_UTC'})
    return files


def deliver_market_data_files(native_context, *, now=None):
    """Validate the native market context and make exact CLOSED-series files."""
    projected = convert_native_market_context(native_context, now=now)
    return prepare_data_files(projected, now=now)


def render_short_prompt(payload, formatted_original, files, *, now=None):
    """Replace only the native formatter's large inline public-context section.

    The source-pinned formatter still establishes payload framing and its one
    operation marker. The wire schema stays internal; only a compact readable
    final-summary request is sent to WEB. Payload/data provenance is unchanged.
    """
    _need(type(payload) is dict and type(payload.get('prompt')) is str
          and type(formatted_original) is str and type(files) is list)
    context = convert_native_market_context(payload.get('context'), now=now)
    if files:
        # Compatibility for callers verifying a pre-migration file bundle.
        _need(files == prepare_data_files(context, now=now))
    else:
        validated_market_context(context, now=now)
    prefix = payload['prompt'] + CONTEXT_SEPARATOR
    _need(formatted_original.startswith(prefix))
    inline_and_suffix = formatted_original[len(prefix):]
    _need(inline_and_suffix.count(SCHEMA_SEPARATOR) == 1)
    _, suffix = inline_and_suffix.split(SCHEMA_SEPARATOR, 1)
    _need(type(payload.get('marker')) is str and payload['marker']
          and suffix.count(payload['marker']) == 1)
    instructions = chart_footer(context['symbol'])
    rendered = payload['prompt'] + '\n\n' + instructions + '\n\n' + compact_summary(payload)
    _need(len(rendered.encode('utf-8')) <= MAX_PROMPT_BYTES and web_prompt_allowed(rendered))
    return rendered


def compact_summary(payload):
    """Keep the wire schema internal while asking for a readable final answer."""
    marker = payload.get('marker')
    _need(type(marker) is str and marker and '\n' not in marker)
    required = payload.get('output_schema', {}).get('required', [])
    from .neurobro_reply import entry_sl_analysis
    if {'symbol', 'side'} <= set(required) and entry_sl_analysis(payload):
        return 'Acuan percakapan: ' + marker
    if set(required) == {'symbols'}:
        summary = 'Akhiri dengan daftar COIN yang dipilih sesuai jumlah permintaan, beserta alasan singkat.'
    elif set(required) == {'symbol', 'order_ref', 'decision'}:
        summary = 'Keputusan akhir: COIN, TAHAN atau BATALKAN untuk order ini, beserta alasan singkat.'
    else:
        # Omit only instructions already explicit in the owner-authored prompt;
        # this renders text, never interprets a market decision or price.
        prompt=payload.get('prompt','')
        parts=[]
        if not all(re.search(r'\b'+field+r'\b',prompt,re.I)
                for field in ('COIN','LONG','SHORT','HOLD','ENTRY','TP','SL')):
            parts.append('Neurobro tentukan keputusan akhir: COIN, LONG/SHORT/HOLD, ENTRY, TP, SL.')
        if not re.search(r'\b(?:RISK\s*REWARD|R[/:]?R)\s*(?:minimal\s*)?1\s*:\s*2\b',prompt,re.I):
            parts.append('RISK REWARD minimal 1:2.')
        if not all(re.search(r'\b'+word+r'\b',prompt,re.I)for word in ('wick','invalidasi')):
            parts.append('SL teknikal memperhitungkan wick dan invalidasi.')
        summary=' '.join(parts)
    return (summary+'\n'if summary else'')+'Acuan percakapan: '+marker


def render_screening_prompt(payload, formatted_original):
    """Present capacity/exclusions naturally, without repeating an output schema."""
    _need(type(payload) is dict and type(payload.get('prompt')) is str
          and type(formatted_original) is str and payload.get('output_schema', {}).get('required') == ['symbols'])
    prefix = payload['prompt'] + CONTEXT_SEPARATOR
    _need(formatted_original.startswith(prefix) and formatted_original[len(prefix):].count(SCHEMA_SEPARATOR) == 1)
    _, suffix = formatted_original[len(prefix):].split(SCHEMA_SEPARATOR, 1)
    _need(type(payload.get('marker')) is str and suffix.count(payload['marker']) == 1)
    context = payload.get('context')
    details = ''
    if context is not None:
        _need(type(context) is dict and set(context) <= {
            'requested_count', 'excluded_symbols', 'replacement_instruction', 'public_excluded_symbols'})
        count, excluded = context.get('requested_count'), context.get('excluded_symbols')
        _need(type(count) is int and count in (1, 2) and type(excluded) is list
              and all(type(symbol) is str and re.fullmatch(r'[A-Z0-9]{1,24}USDT', symbol) for symbol in excluded))
        _need(screening_public_exclusions_valid(context))
        details = f'\n\nKapasitas saat ini {count} coin. '
        if 'public_excluded_symbols' in context:
            public = context['public_excluded_symbols']
            if public:
                details += 'Hindari coin dengan posisi atau limit entry aktif: ' + ', '.join(public) + '.'
        elif excluded:
            details += 'Pilih coin pengganti; jangan mengulang coin berikut dalam siklus ini: ' + ', '.join(excluded) + '.'
    result = payload['prompt'] + details + '\n\n' + compact_summary(payload)
    _need(len(result.encode('utf-8')) <= MAX_PROMPT_BYTES and web_prompt_allowed(result))
    return result
