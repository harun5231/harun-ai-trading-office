"""Read a current Neurobro decision without turning conversation into orders.

The caller binds the current operation/coin. Prices come only from an explicit
final summary in this reply; another coin, an old scenario, or unreadable input
cannot supply missing fields. Native JSON remains a separate compatible input.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
import hashlib
import json
import math
import re


class ReplyIncomplete(ValueError):
    pass


PAIR = r'[A-Z0-9]{1,20}(?:[/ -]?USDT)'
_PAIR = re.compile(r'(?<![A-Z0-9])(' + PAIR + r')(?![A-Z0-9])', re.I)
_COIN_LABEL = r'(?:COIN|KOIN|SYMBOL|SIMBOL)(?:\s*[:=]\s*|[ \t]+)'
_COIN = re.compile(r'^\s*' + _COIN_LABEL + '(' + PAIR + r')\b', re.I | re.M)
_COIN_HEADING = re.compile(r'^\s*(' + PAIR + r')\s*(?:[-—:|]\s*|\s+)'
    r'(?:LONG|SHORT|HOLD)\s*[.!]?\s*$', re.I | re.M)
_FINAL = re.compile(r'^\s*(?:ringkasan|keputusan|setup)\s+(?:akhir|final|aktif)\b[^\n]*', re.I | re.M)
_SCREENING_PICK = re.compile(r'^[ \t]*(?:RINGKASAN|DAFTAR)[ \t]+PICKS?[ \t]*:?[ \t]*$', re.I | re.M)
# Negating proof of a visual candle count does not negate readability. The
# outer material/receipt checks still own actual CSV counts and chart coverage;
# a separate missing, unreadable, inconsistent or wrong-material complaint
# remains a technical failure even when this count caveat is also present.
_VISUAL_COUNT_PROOF = (r'(?:dapat[ \t]+)?membuktikan[ \t]+(?:bahwa[ \t]+)?'
    r'(?:(?:seluruh|semua|sebanyak|setidaknya|minimal|sekurang-kurangnya)[ \t]+)?'
    r'\d{1,4}[ \t]+(?:candle|candlestick|bar)[ \t]+'
    r'(?:tertutup[ \t]+)?(?:terlihat|tampak|kelihatan)\b')
_TECHNICAL = re.compile(
    r'(?:\b(?:gambar|screenshot|chart|csv|lampiran|data)\b[^.!?\n]{0,100}'
    r'\b(?:tidak|belum|kurang|gagal|tak)\b(?![ \t]+' + _VISUAL_COUNT_PROOF + r')'
    r'[^.!?\n]{0,70}'
    r'\b(?:terbaca|terlihat|lengkap|konsisten|diunggah|diterima|tersedia)\b|'
    r'\b(?:tidak|belum|gagal)\b[^.!?\n]{0,70}'
    r'\b(?:membaca|melihat|menerima|mengakses)\b[^.!?\n]{0,70}'
    r'\b(?:gambar|screenshot|chart|csv|lampiran|data)\b|'
    r'\b(?:belum|tidak)\s+ada\s+(?:gambar|screenshot|chart|csv|lampiran|data)\b|'
    r'\b(?:screenshot|gambar|csv|lampiran|data)\b[^.!?\n]{0,60}'
    r'\b(?:kurang|belum|tidak)\s+(?:cukup|jelas|tajam)\b|'
    r'\b(?:screenshot|gambar|csv|lampiran)\b[^.!?\n]{0,60}'
    r'\b(?:salah|berbeda|bukan)\b)', re.I)


# These narrow, positive statements/caveats do not say data is unreadable.
# Apply only to an authored analysis HOLD, with an explicit readable witness.
# A complete negative answer to "which attachment was unreadable?" is a
# positive witness. Never remove a shorter fragment from a genuine complaint.
_NO_UNREADABLE_PART = (
    r'(?:^|(?<=[.!?\n]))[ \t]*(?:tidak|tak)\s+ada\s+(?:satu\s+pun\s+)?'
    r'(?:bagian\s+(?:dari\s+)?)?lampiran\s+yang\s+(?:(?:tampak|terlihat)\s+)?'
    r'(?:tidak|tak)\s+terbaca(?=[ \t]*(?:[.!]|$))')
_ENTRY_CONFIRMATION_ONLY = re.compile(
    r'(?:^|(?<=[;.!?\n]))[ \t]*(?:level\s+dari\s+)?csv(?:\s+(?:15m|1h))?\s+saja\s+(?:belum|tidak)\s+cukup\s+untuk\s+'
    r'(?:menentukan|mengonfirmasi|menetapkan)\s+entry(?:\s+saat\s+ini)?(?=[ \t]*(?:[.!]|$))', re.I)
# A live chart includes the running candle. Its capture time can differ
# slightly from the last closed CSV candle even when both files are readable.
_CHART_AND_CSV = (
    r'(?:(?:screenshot|chart)\s+dan\s+(?:kedua\s+)?csv|'
    r'csv\s+dan\s+(?:kedua\s+)?(?:screenshot|chart))')
_READABLE_CAPTURE_TIME = re.compile(
    r'((?:^|(?<=[.!?;\n]))[ \t]*(?:(?:kedua|dua|semua)\s+)?'
    + _CHART_AND_CSV + r'\s+(?:sudah\s+)?terbaca'
    r'\s*,?\s+(?:tetapi|tapi|namun)\s+(?:waktunya|waktu\s+pengambilan(?:nya)?)\s+)'
    r'(?:sedikit\s+berbeda|berbeda\s+sedikit)(?=[ \t]*:\s*(?:csv|chart|screenshot|candle)\b)', re.I)
_CAPTURE_CONFLICT = re.compile(
    r'\b(?:csv|chart|screenshot|gambar|lampiran|data|simbol|waktu)\b[^.!?\n]{0,60}'
    r'\b(?:tidak|belum|tak)\s+(?:sepenuhnya\s+)?(?:cocok|sesuai|selaras|sinkron|konsisten)\b', re.I)
# A price comparison is explained only when the adjacent sentence explicitly
# identifies the screenshot's live bar. Leave all other discrepancies intact.
_LIVE_QUOTE_COMPARISON = re.compile(
    r'(\b(?:screenshot|chart)\s+menampilkan\s+candle'
    r'(?:\s+(?:\d{1,2}:\d{2}(?::\d{2})?|UTC|15m|1h)){0,3}'
    r'\s+(?:yang\s+)?(?:masih\s+)?berjalan[.!])\s+'
    r'(?:jadi\s+)?harga\s+csv\s+terakhir\s+tidak\s+sepenuhnya\s+cocok\s+'
    r'dengan\s+harga\s+(?:pada|di)\s+(?:screenshot|chart)(?=[ \t]*(?:[.!]|$))', re.I)
# A nearby file name does not make the file the subject of every predicate.
# Limit the exception to an explicit first-person time correction or an
# explicit denial of a closed-bar discrepancy explained by live movement.
_HOLD_ATTRIBUTION = re.compile(
    r'(\b(?:saya|kami|aku)\s+(?:sebelumnya\s+)?)(salah)'
    r'(?=\s+(?:membaca|menafsirkan)\s+(?:waktu|jam)\s+'
    r'(?:akhir|tutup|penutupan)(?:nya)?\b)'
    r'|(\b(?:perubahan|pergerakan)\s+(?:intrabar|candle\s+(?:yang\s+)?(?:masih\s+)?berjalan)'
    r'\s*[,;:–—-]\s*)(bukan)(?=\s+(?:ketidakcocokan|ketidaksesuaian|perbedaan)'
    r'\s+(?:pada|di)\s+(?:candle|bar)\s+(?:yang\s+)?(?:sudah\s+)?tertutup\b)', re.I)


def _mask_attribution(match):
    # Preserve the file subject, clause boundaries and every other complaint.
    marker = match[2] or match[4]
    return match[0][:-len(marker)] + ' ' * len(marker)


_READABLE_ANALYSIS_INPUT = re.compile(
    r'\b(?:(?:keempat|semua|seluruh)\s+)?lampiran(?:\s+(?:baru|terbaru|ini|saat\s+ini))?'
    r'\s+(?:(?:sudah|kini|sekarang|dapat|bisa)\s+)*terbaca\b'
    r'|\b' + _CHART_AND_CSV + r'\s+(?:(?:sudah|kini|sekarang|dapat|bisa)\s+)*terbaca\b'
    r'|' + _NO_UNREADABLE_PART,
    re.I)
_ANALYSIS_INPUT_NONCOMPLAINTS = tuple(re.compile(p, re.I) for p in (
    _NO_UNREADABLE_PART,
    # In a readable, authored HOLD, "bukan entry saat ini" describes
    # the signal. Keep CSV and any separate file complaints in scope.
    r'\b(?:arah|konfirmasi|setup|entry|sinyal|struktur)[ \t]*[,;:][ \t]+bukan[ \t]+'
    r'(?:entry|sinyal|setup|konfirmasi|arah)[ \t]+saat[ \t]+ini(?=[ \t]*(?:[.!;]|$))',
    r'\bharga\s+(?:pada\s+)?(?:(?:dua|kedua)\s+)?screenshot\s+(?:juga\s+)?'
    r'(?:berbeda\s+sedikit|sedikit\s+berbeda)\s+karena\s+diambil\s+pada\s+'
    r'(?:momen|waktu)\s+(?:yang\s+)?berbeda(?=[ \t]*(?:[.!]|$))',
    # A live screenshot quote isn't the closed candle's final price.
    r'\b(?:kuotasi|harga)\s+(?:pada\s+)?screenshot(?:\s+sekitar)?'
    r'\s+\$?\d+(?:[.,]\d+)*\s+bukan\s+(?:nilai\s+)?close\s+candle\s+(?:yang\s+)?sudah\s+final\b',
    # A live price/closed CSV difference does not imply a data error.
    r'\bclose\s+csv\s+tidak\s+dengan\s+sendirinya\s+menandakan\s+data\s+salah\b',
    # "No discrepancy is visible" is the opposite of file unreadability.
    # Keep the subject intact so that a separate file defect still blocks.
    r'(?:^|(?<=[;,.!]))\s*(?:tidak|tak)\s+(?:terlihat|tampak)\s+'
    r'(?:adanya\s+)?(?:kesalahan|masalah)\s+format(?=[ \t]*(?:[.!;]|$))',
    r'\btidak\s+terlihat\s+ketidakcocokan\s+ohlc\b',
    r'\bscreenshot\s+dapat\s+diambil\s+pada\s+momen\s+berbeda\b',
))
_CURRENT_INPUT_EXCEPTION = re.compile(
    r'\bkecuali\s+(?:(?:kedua|salah\s+satu|file|berkas)\s+)*'
    r'(?:csv|chart|screenshot|gambar|lampiran)\b'
    r'|\bchart\s+(?:(?:15m|1h|yang\s+dikirim)\s+)?salah\b'
    r'|\b(?:csv|chart|screenshot|gambar|lampiran)\b[^.!?\n]{0,40}'
    r'\b(?:tidak|belum|tak)\s+(?:(?:dapat|bisa)\s+)?(?:dibaca|divalidasi|dicocokkan)\b',
    re.I)
_WAITING_MARKET_CONFIRMATION = re.compile(
    r'\bcandle(?:\s+(?:15m|1h|terbaru|terakhir|berjalan)){0,3}\s+belum\s+(?:tertutup|tutup|selesai)\b'
    r'|\bbelum\s+(?:memberi(?:kan)?|mendapat|ada)\s+'
    r'(?:konfirmasi\s+(?:entry|setup)|setup\s+terkonfirmasi)\b'
    r'|\bbelum\s+mengonfirmasi\s+(?:entry|setup)\b'
    r'|\b(?:lonjakan|wick|volatilitas)\b[^.!?\n]{0,50}\bterlalu\s+(?:tajam|tinggi)\s+'
    r'untuk\s+entry(?:\s+scalp)?\s+yang\s+terkonfirmasi\b', re.I)
_TOP50_ANALYSIS_PROMPT_SHA256 = 'c56acdf2816e9aced208b7d29ab636b95389db7be00a1bf6abe9122e598aa231'
_ATTACHMENT_FALLBACK_QUESTION = 'Bagian mana dari lampiran yang belum terbaca atau tidak konsisten?'


_ENTRY_SL_PROMPT_SHA256 = '387fad56273816240bea91d875e869488cf11f54667f954a675bbd4e9f0ddca0'


_ADVISORY_PROMPT_SHA256 = '45234a741601d0f21aeefe0759620a28c996bfab2ecac15bad5fd487efb95555'
_CHART_PROMPT_SHA256 = '6e87ec6afd90979bfbec22a371bf6340f831f0597bc0dcea33c5d3ba0cb8127d'
_ADVISORY_TEMPLATES = (_ADVISORY_PROMPT_SHA256, _CHART_PROMPT_SHA256)


def _analysis_template(payload):
    context = payload.get('context')
    if not isinstance(context, dict):
        return None
    symbol, operation, prompt = context.get('symbol'), payload.get('operation'), payload.get('prompt')
    if (type(symbol) is type(operation) is type(prompt) is str
            and re.fullmatch(r'[A-Z0-9]{1,24}USDT', symbol)
            and operation.endswith(':analysis-v9:' + symbol)):
        return hashlib.sha256(prompt.replace(symbol, '[COIN]').encode()).hexdigest()
    return None


def _is_top50_analysis(payload):
    return _analysis_template(payload) in (_TOP50_ANALYSIS_PROMPT_SHA256, _ENTRY_SL_PROMPT_SHA256, *_ADVISORY_TEMPLATES)


def entry_sl_analysis(payload):
    return _analysis_template(payload) in (_ENTRY_SL_PROMPT_SHA256, *_ADVISORY_TEMPLATES)


def advisory_analysis(payload):
    return type(payload) is dict and _analysis_template(payload) in _ADVISORY_TEMPLATES


def _analysis_marker(operation):
    return 'HARUN_' + hashlib.sha256(operation.encode()).hexdigest()[:32]


def public_analysis_prompt(payload):
    """Separate the internal operation identity from the public market time.

    Different passes of the same coin use fresh Binance data. The request
    fixes its timestamp before dispatch, so a replay renders byte-for-byte.
    """
    if not advisory_analysis(payload) or payload.get('marker') != _analysis_marker(payload['operation']):
        raise ValueError('ANALYSIS_PROMPT_UNVERIFIED')
    server = payload['context'].get('server_time')
    if type(server) is not int or not 0 < server <= 10**16:
        raise ValueError('ANALYSIS_PROMPT_UNVERIFIED')
    stamp = datetime.fromtimestamp(server // 1000, timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    return payload['prompt'].replace('Lampiran: chart asli',
        f'Waktu data: {stamp}.{server % 1000:03d} UTC. Lampiran: chart asli', 1)


def analysis_prompt_bound(payload, rendered):
    """Validate the public turn against its original operation, never the answer."""
    marker = payload.get('marker')
    if type(rendered) is not str or type(marker) is not str or not marker:
        return False
    if not advisory_analysis(payload):
        return rendered.count(marker) == 1
    try:
        return public_analysis_prompt(payload) == rendered
    except (ValueError, OverflowError, OSError):
        return False


def archived_analysis_prompt(rendered, *, operation=None):
    """Recognize a dated owner template only after checking its archived hash.

    Old room anchors may lack the full market payload. This is never a
    substitute for the payload and material checks on the active request.
    """
    if type(rendered) is not str:
        return False
    symbol = re.match(r'Aku berikan data chart realtime pada coin ([A-Z0-9]{1,18}USDT) ', rendered)
    if not symbol or (operation is not None and not operation.endswith(':analysis-v9:' + symbol[1])):
        return False
    stamp = re.search(r'Waktu data: (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}) UTC\. (?=Lampiran: chart asli)', rendered)
    if not stamp:
        return False
    try:
        datetime.strptime(stamp[1], '%Y-%m-%d %H:%M:%S.%f')
    except ValueError:
        return False
    template = (rendered[:stamp.start()] + rendered[stamp.end():]).replace(symbol[1], '[COIN]')
    return hashlib.sha256(template.encode()).hexdigest() in _ADVISORY_TEMPLATES


def generic_attachment_question(question):
    if not isinstance(question, str):
        return False
    first = ' '.join(question.strip().split('\n', 1)[0].split())
    return first.casefold() == _ATTACHMENT_FALLBACK_QUESTION.casefold()


def _analysis_hold_summary(value):
    return (type(value) is dict and set(value) in (
            {'COIN', 'ARAH'}, {'COIN', 'ARAH', 'ENTRY', 'TP', 'SL'}, {'COIN', 'ARAH', 'ENTRY', 'SL'})
        and type(value['COIN']) is str and re.fullmatch(PAIR, value['COIN'], re.I) is not None
        and type(value['ARAH']) is str and value['ARAH'].upper() == 'HOLD'
        and all(value.get(key) is None for key in ('ENTRY', 'TP', 'SL')))


def _technical_analysis_text(text, *, hold=False):
    if hold:
        # Preserve the subjects for any separate complaint. This local
        # classification never edits the reply, its digest or a trade setup.
        timing_text, notes = _READABLE_CAPTURE_TIME.subn(r'\1', text)
        if notes:
            timing_text = _LIVE_QUOTE_COMPARISON.sub(r'\1', timing_text)
            if _CURRENT_INPUT_EXCEPTION.search(text) or _CAPTURE_CONFLICT.search(timing_text):
                return True
            text = timing_text
        attributed, count = _HOLD_ATTRIBUTION.subn(_mask_attribution, text)
        if count:
            if _CURRENT_INPUT_EXCEPTION.search(text) or _CAPTURE_CONFLICT.search(text):
                return True
            text = attributed
        # Lack of a market entry signal in the CSV alone is distinct from
        # absent files. Keep every other clause subject to the same checks.
        text = _ENTRY_CONFIRMATION_ONLY.sub(' ', text)
    if hold and _READABLE_ANALYSIS_INPUT.search(text):
        if _CURRENT_INPUT_EXCEPTION.search(text) or _CAPTURE_CONFLICT.search(text):
            return True
        for pattern in _ANALYSIS_INPUT_NONCOMPLAINTS:
            text = pattern.sub(' ', text)
    return _TECHNICAL.search(text) is not None


def analysis_input_unreadable(reply, *, readable_hold_caveats=False):
    """Classify only author bytes; never change a transcript or receipt digest."""
    if not readable_hold_caveats:
        return _TECHNICAL.search(reply) is not None
    try:
        tail = _json_tail(reply)
    except ReplyIncomplete:
        tail = None
    if tail is None or not _analysis_hold_summary(tail[0]):
        return _TECHNICAL.search(reply) is not None
    return _technical_analysis_text(clean(tail[1]), hold=True)


def confirmed_readable_market_hold(reply, requested):
    """A same-coin present market HOLD after readability, not unresolved price/RR."""
    if not isinstance(reply, str) or not isinstance(requested, str):
        return False
    if _current_hold_with_future_trades(reply, requested):
        return True
    return (_READABLE_ANALYSIS_INPUT.search(clean(reply)) is not None
        and _WAITING_MARKET_CONFIRMATION.search(clean(reply)) is not None
        and not analysis_input_unreadable(reply, readable_hold_caveats=True)
        and author_market_hold(reply, requested, readable_hold_caveats=True))


_SCREENING_ENTRY_CAVEAT = re.compile(
    r'\bdata(?:\s+(?:pasar|yang\s+(?:ada|tersedia)|saat\s+ini)){0,2}'
    r'\s+(?:belum|tidak)\s+cukup(?=\s+untuk\s+(?:'
    r'(?:menetapkan|menentukan|memberi(?:kan)?|memastikan)\s+(?:arah\s+(?:entry|LONG\s+atau\s+SHORT)'
    r'|(?:level|sinyal)\s+entry)\b|'
    r'menyebut\s+(?:(?:salah\s+satunya|keduanya)\s+)?(?:punya|memiliki)\s+peluang\s+profit\s+tinggi\b))',
    re.I)


def screening_input_unreadable(text):
    """Distinguish limitations on entry advice from unreadable screening input."""
    return bool(text.strip()) and _TECHNICAL.search(_SCREENING_ENTRY_CAVEAT.sub(' ', clean(text))) is not None


def symbol(value):
    return re.sub(r'[/ -]', '', value).upper()


def clean(reply):
    if not isinstance(reply, str) or not reply.strip():
        raise ReplyIncomplete('NEUROBRO_REPLY_INCOMPLETE')
    # Formatting is not content: preserve all numeric and ordinary text values.
    text = reply.replace('\r\n', '\n').replace('**', '').replace('`', '').strip()
    return re.sub(r'(?m)^\s*(?:#{1,6}\s+|[-*]\s+)', '', text)


def attributed_symbols(reply):
    # Unlabelled numeric USDT values are money amounts, including a regex
    # match starting after a decimal point (2.50 USDT). Explicit COIN labels
    # retain their original authority; catalog validation still owns listings.
    values = {symbol(match.group(1)) for match in _PAIR.finditer(reply)
        if not symbol(match.group(1))[:-4].isdigit()}
    values.update(symbol(value) for value in re.findall(
        r'\b' + _COIN_LABEL + r'\$?(' + PAIR + r')\b', reply, re.I))
    return values


def coin_block(reply, requested):
    text = clean(reply)
    if not re.fullmatch(r'[A-Z0-9]{1,20}USDT', requested or ''):
        raise ReplyIncomplete('NEUROBRO_COIN_UNVERIFIED')
    headers = sorted([(match.start(), symbol(match.group(1)))
        for pattern in (_COIN, _COIN_HEADING) for match in pattern.finditer(text)])
    if headers:
        # A general input complaint before any coin header applies to the
        # material as a whole; a new whitespace header must not hide it.
        if _TECHNICAL.search(text[:headers[0][0]]):
            raise ReplyIncomplete('NEUROBRO_INPUT_UNREADABLE')
        choices = [(start, text[start:headers[index + 1][0]
            if index + 1 < len(headers) else len(text)])
            for index, (start, selected) in enumerate(headers) if selected == requested]
        if not choices:
            raise ReplyIncomplete('NEUROBRO_FOREIGN_COIN')
        # An explicit final summary supersedes an earlier card for this coin.
        finals = [match.start() for match in _FINAL.finditer(text)]
        final = finals[-1] if finals else None
        current = [block for start, block in choices if final is not None and start > final]
        if current:
            return current[-1]
        if len(choices) != 1:
            raise ReplyIncomplete('NEUROBRO_DECISION_CONFLICT')
        if final is not None and final > choices[0][0] and len(headers) == 1:
            return text[final:]  # Same sole coin; an explicit final answer supersedes its card.
        return choices[0][1]
    if attributed_symbols(text) != {requested}:
        raise ReplyIncomplete('NEUROBRO_COIN_UNVERIFIED')
    finals = list(_FINAL.finditer(text))
    return text[finals[-1].start():].strip() if finals else text


def _decision(block, allowed):
    expression = r'\b(' + '|'.join(allowed) + r')\b'
    labelled = re.findall(r'(?:^|[;|\n])\s*(?:ARAH|POSISI|KEPUTUSAN|STATUS|SETUP)'
        r'(?:\s+(?:AKHIR|FINAL|AKTIF))?\s*[:=]\s*' + expression, block, re.I)
    standalone = re.findall(r'^\s*' + expression + r'\s*(?:[.!]|$)', block, re.I | re.M)
    headings = re.findall(r'^\s*' + PAIR + r'\s*(?:[-—:|]\s*|\s+)'
        + expression + r'\s*[.!]?\s*$', block, re.I | re.M)
    # A native human summary may use a bare direction cell after its explicit
    # coin, while the full coin block still owns input/conflict/condition checks.
    summary = []
    if set(allowed) == {'LONG', 'SHORT', 'HOLD'}:
        lines = re.findall(r'^\s*(?:Ringkasan(?:\s+(?:akhir|final|aktif))?\s*[:=]\s*)?'
            + _COIN_LABEL + r'\$?' + PAIR + r'(?:[ \t]+Perpetual)?\s*\|([^\n]*)', block, re.I | re.M)
        for line in lines:
            for field in line.split('|'):
                match = re.fullmatch(expression, field.strip(), re.I)
                if match:
                    summary.append(match.group(1))
    values = {value.upper() for value in [*labelled, *standalone, *headings, *summary]}
    if len(values) != 1:
        raise ReplyIncomplete('NEUROBRO_DECISION_CONFLICT' if values else 'NEUROBRO_REPLY_INCOMPLETE')
    return values.pop()


def _level(block, names):
    labels = '|'.join(names)
    values = re.findall(r'(?:^|[;|\n])\s*(?:' + labels + r')\s*[:=]\s*([^;|\n]+)', block, re.I)
    if len(values) != 1:
        raise ReplyIncomplete('NEUROBRO_LEVEL_INCOMPLETE')
    text = values[0].strip().removeprefix('$').strip()
    text = re.sub(r'\s*USDT$', '', text, flags=re.I).strip()
    # A range, multiple targets, thousands separator, or scenario annotation
    # needs clarification rather than guessing which price was intended.
    if not re.fullmatch(r'\d{1,32}(?:[.,]\d{1,24})?', text):
        raise ReplyIncomplete('NEUROBRO_LEVEL_AMBIGUOUS')
    if ',' in text:
        if len(text.rsplit(',', 1)[1]) == 3:
            raise ReplyIncomplete('NEUROBRO_LEVEL_AMBIGUOUS')
        text = text.replace(',', '.')
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ReplyIncomplete('NEUROBRO_LEVEL_AMBIGUOUS') from None
    if not value.is_finite() or value <= 0:
        raise ReplyIncomplete('NEUROBRO_LEVEL_AMBIGUOUS')
    return format(value, 'f')


def _inline_summary_fields(block):
    # Native textContent may flatten a structured COIN/ARAH/ENTRY/TP/SL
    # summary into one line. Restore field boundaries only for that explicit
    # coin-qualified form; ordinary prose keeps its original interpretation.
    direction = (r'(?:ARAH|POSISI|KEPUTUSAN|STATUS|SETUP)'
        r'(?:[ \t]+(?:AKHIR|FINAL|AKTIF))?[ \t]*[:=][ \t]*(?:LONG|SHORT|HOLD)\b')
    prefix = re.compile(r'^[ \t]*(?:Ringkasan[ \t]+)?' + _COIN_LABEL + r'\$?(' + PAIR + r')'
        r'(?:[ \t]+Perpetual)?[ \t]+' + direction, re.I)
    labels = (r'(?:ARAH|POSISI|KEPUTUSAN|STATUS|SETUP)(?:[ \t]+(?:AKHIR|FINAL|AKTIF))?'
        r'|LIMIT ENTRY|ENTRY LIMIT|ENTRY_PRICE|ENTRY|STOP LOSS|STOP_LOSS|SL'
        r'|TAKE PROFIT|TAKE_PROFIT|TP')
    pipe = re.compile(r'^[ \t]*(?:Ringkasan(?:[ \t]+(?:akhir|final|aktif))?[ \t]*[:=][ \t]*)?'
        + _COIN_LABEL + r'\$?(' + PAIR + r')(?:[ \t]+Perpetual)?[ \t]*\|', re.I)
    level_labels = r'LIMIT ENTRY|ENTRY LIMIT|ENTRY_PRICE|ENTRY|STOP LOSS|STOP_LOSS|SL|TAKE PROFIT|TAKE_PROFIT|TP'
    lines = []
    for line in block.split('\n'):
        selected = pipe.match(line)
        if selected:
            if attributed_symbols(line) != {symbol(selected.group(1))}:
                raise ReplyIncomplete('NEUROBRO_COIN_UNVERIFIED')
            cells = line.split('|')
            for index in range(1, len(cells)):
                # A labelled price cell may use a space rather than a colon.
                # Preserve its entire value so ranges, prose and conflicting
                # levels still fail the ordinary full-block checks below.
                field = re.fullmatch(r'([ \t]*(?:' + level_labels + r'))[ \t]+([^ \t:=].*)', cells[index], re.I)
                if field:
                    cells[index] = field.group(1) + ': ' + field.group(2)
            line = '|'.join(cells)
        match = prefix.match(line)
        if match:
            if attributed_symbols(line) != {symbol(match.group(1))}:
                raise ReplyIncomplete('NEUROBRO_COIN_UNVERIFIED')
            # A labelled RR-only annotation is metadata, not part of TP. Keep
            # every other suffix intact so ranges, extra prices and prose fail.
            line = re.sub(r'[ \t]+-[ \t]+(R[ \t]*:[ \t]*R(?:[ \t]+bersih)?[ \t]+'
                r'\d{1,16}(?:[.,]\d{1,16})?[ \t]*:[ \t]*\d{1,16}(?:[.,]\d{1,16})?)'
                r'(?=[ \t]+(?:' + labels + r')[ \t]*[:=]|[ \t]*$)',
                r'\n\1', line, flags=re.I)
            line = re.sub(r'[ \t]+(?=(?:' + labels + r')[ \t]*[:=])', '\n', line, flags=re.I)
        lines.append(line)
    return '\n'.join(lines)


def _json_decoder(*, preserve_keys=False):
    def unique(items):
        result = {}; seen = set()
        for key, value in items:
            normalized = key.upper()
            if normalized in seen:
                raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
            seen.add(normalized)
            result[key if preserve_keys else normalized] = value
        return result
    return json.JSONDecoder(object_pairs_hook=unique, parse_float=Decimal,
        parse_int=Decimal, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))


def _json_tail(reply, *, preserve_keys=False):
    """Decode a complete final JSON value without editing its authored bytes.

    Text before the value remains available for contradiction/input checks.
    Objects inside explanation or examples cannot replace the final answer.
    This decoder grants no receipt, material, market or execution authority.
    """
    if not isinstance(reply, str):
        return None
    text = reply.strip()
    fences = list(re.finditer(r'```(?:json)?[ \t]*\n?([\s\S]*?)\n?```', text, re.I))
    if fences and not text[fences[-1].end():].strip():
        body = fences[-1][1].strip()
        if not body.startswith(('{', '[')):
            return None
        try:
            value = _json_decoder(preserve_keys=preserve_keys).decode(body)
        except (ValueError, TypeError, AttributeError, RecursionError):
            raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID') from None
        return value, text[:fences[-1].start()].strip()
    # raw_decode owns nested objects, string escapes and number lexemes. A
    # candidate is final only when nothing follows its complete JSON value.
    malformed = False
    for match in re.finditer(r'[\[{]', text):
        start = match.start()
        try:
            value, end = _json_decoder(preserve_keys=preserve_keys).raw_decode(text, start)
        except (ValueError, TypeError, AttributeError, RecursionError):
            if (re.match(r'\{\s*"', text[start:]) and re.search(
                    r'"(?:SYMBOLS|COIN|ARAH|KEPUTUSAN)"[ \t]*:', text[start:], re.I)):
                malformed = True
            continue
        if not text[end:].strip():
            if malformed:
                raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
            return value, text[:start].strip()
    if malformed:
        raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
    return None


def _explanation_scope(prefix, *, screening=False, analysis_hold=False):
    text = clean(prefix) if prefix.strip() else ''
    unreadable = screening_input_unreadable(text) if screening else _technical_analysis_text(text, hold=analysis_hold)
    if unreadable:
        raise ReplyIncomplete('NEUROBRO_INPUT_UNREADABLE')
    finals = list(_FINAL.finditer(text))
    return text[finals[-1].start():] if finals else text


def _public_json_tail(reply, phase, *, readable_hold_caveats=False):
    tail = _json_tail(reply)
    if tail is None:
        return None
    value, prefix = tail
    if type(value) is not dict:
        return None
    if not {'COIN', 'ARAH', 'SYMBOLS', 'KEPUTUSAN'}.intersection(value):
        return None  # Existing marker-bound native protocol is a separate ABI.
    if phase == 'SCREENING':
        if 'SYMBOLS' not in value:
            raise ReplyIncomplete('NEUROBRO_JSON_PHASE_MISMATCH')
        # Lowercase `symbols` is the historical marker-bound native ABI.
        # Only the explicit public key can authorize an unmarked deterministic
        # WEB summary. Existing real Mini reviews can still read either form.
        authored = _json_tail(reply, preserve_keys=True)[0]
        if 'SYMBOLS' not in authored:
            return None
    elif phase == 'ANALYSIS':
        if not {'COIN', 'ARAH'} <= set(value):
            raise ReplyIncomplete('NEUROBRO_JSON_PHASE_MISMATCH')
    elif phase == 'PENDING_REVIEW':
        if not {'COIN', 'KEPUTUSAN'} <= set(value):
            raise ReplyIncomplete('NEUROBRO_JSON_PHASE_MISMATCH')
    _explanation_scope(prefix, screening=phase == 'SCREENING',
                       analysis_hold=readable_hold_caveats and phase == 'ANALYSIS' and _analysis_hold_summary(value))
    return value, prefix


def _same_analysis_json(left, right):
    if set(left) != set(right):
        return False
    if any(type(left.get(key)) is not str or type(right.get(key)) is not str
            for key in ('COIN', 'ARAH')):
        return False
    if symbol(left['COIN']) != symbol(right['COIN']) or left['ARAH'].upper() != right['ARAH'].upper():
        return False
    try:
        return all(left[key] is None and right[key] is None or
            left[key] is not None and right[key] is not None and
            Decimal(str(left[key]).replace(',', '.')) == Decimal(str(right[key]).replace(',', '.'))
            for key in ('ENTRY', 'TP', 'SL') if key in left)
    except (InvalidOperation, KeyError):
        return False


def _future_reassessment_clause(text):
    return (not text.rstrip().endswith(':')
        and re.search(r'\b(?:jika|apabila|asalkan)\b', text, re.I)
        and re.search(r'\b(?:nanti|berikutnya|mendatang)\b', text, re.I)
        and re.search(r'\b(?:evaluasi|tinjau|bahas|review)\b', text, re.I)
        and not re.search(r'\b(?:bersyarat|alternatif|skenario)\b', text, re.I))


# A limit price alone may wait for a retrace. Reaching that price cannot
# also prove a subsequent rejection, failed reclaim or candle confirmation.
_ENTRY_CONFIRMATION = re.compile(
    r'\bentry\s*[:=]\s*\$?\s*\d{1,32}(?:[.,]\d{1,24})?\s+'
    r'(?:selepas|setelah|jika|apabila|bila|hanya\s+(?:jika|setelah))\b'
    r'(?:[^.!?;]|(?<=\d)\.(?=\d)){0,180}?'
    r'\b(?:gagal\s+(?:reclaim|menembus|menembusi)|failed\s+reclaim|'
    r'konfirmasi|pengesahan|penolakan|rejection|reject|candle\s+(?:close|tutup))\b', re.I)


# A pending market trigger can be in a different paragraph from the JSON.
# Do not mistake an active limit waiting for a fill for a future setup.
_ENTRY_PENDING = re.compile(
    r'\b(?:entry|setup|limit|long|short)\s+(?:ini\s+)?(?:masih\s+)?belum\s+(?:aktif|valid|terkonfirmasi)\b'
    r'|\b(?:syarat|konfirmasi|pemicu|trigger)\b[^.!?;\n]{0,55}\bbelum\s+(?:terpenuhi|terkonfirmasi|terjadi|ada)\b'
    r'|\b(?:entry|setup|limit|long|short)\s+(?:(?:ini|baru|aktif|valid|berlaku|boleh|bisa|dilakukan)\s+){0,4}'
    r'(?:hanya\s+(?:jika|setelah)|baru\s+(?:setelah|jika)|bersyarat)\b'
    r'|\b(?:tunggu|menunggu|perlu|butuh|wajib|harus\s+ada|baru\s+setelah|hanya\s+setelah|'
    r'(?:entry|long|short)\s+(?:setelah|selepas|jika|bila|kalau|apabila))\s+'
    r'(?:(?:ada|hasil|satu|15m|1h)\s+){0,2}'
    r'(?:konfirmasi|pengesahan|rejection|penolakan|reclaim|breakout|candle|close|penutupan|'
    r'gagal\s+reclaim)\b', re.I)
_TRIGGER_MET = re.compile(
    r'(?:^|[.!;\n])\s*(?:ya,?\s+)?(?:syarat|konfirmasi|pemicu|trigger|candle|rejection|penolakan|reclaim|breakout)\b'
    r'[^.!?;\n]{0,60}\b(?:sudah|telah)\s+(?:terpenuhi|terjadi|terkonfirmasi|tutup|ditutup|close|selesai|valid|'
    r'dikonfirmasi)\b', re.I)


def _pending_trigger(text):
    scope = re.sub(r'\b(?:tanpa|tidak|tak)\s+(?:perlu\s+|harus\s+)?(?:menunggu|tunggu|butuh|perlu)\b', '', text,
                   flags=re.I)
    return _ENTRY_CONFIRMATION.search(scope) or _ENTRY_PENDING.search(scope)


def parse_reviewed_analysis(turns, payload):
    """The same operation's prior trigger also binds a recovered follow-up.

    A repeated price card cannot discharge an explicit outstanding condition.
    Confirmation in the author's prose is still subject to the existing Mini,
    material, source and Risk Manager checks.
    """
    latest = turns[-1]['text']
    output = parse_reply_for_payload(latest, payload)
    if output.get('side') not in ('LONG', 'SHORT') or not advisory_analysis(payload):
        return output
    for turn in reversed(turns[1::2]):
        text = clean(turn['text'])
        if _pending_trigger(text):
            raise ReplyIncomplete('NEUROBRO_SETUP_CONDITIONAL')
        if _TRIGGER_MET.search(text):
            break
    return output


def _conditional_json_intro(scope, allowed):
    """A condition on the decision differs from a separate future caveat."""
    intro = scope.strip().split('\n')[-1]
    conditional = r'\b(?:jika|apabila|asalkan|bersyarat|alternatif|skenario)\b'
    if re.search(conditional, intro, re.I):
        if not _future_reassessment_clause(intro):
            return True
    direction = '(?:' + '|'.join(allowed) + ')'
    return re.search(r'(?:^|[;|\n])\s*(?:(?:ARAH|POSISI|KEPUTUSAN|STATUS|SETUP)'
        r'(?:\s+(?:AKHIR|FINAL|AKTIF))?\s*[:=]\s*)?' + direction
        + r'\b[^.!?;|\n]*\b(?:jika|apabila|asalkan|bersyarat)\b', scope, re.I) is not None


_SCREENING_METRIC = re.compile(r'(?i)[~≈]?[+\-−]?\$?(?:[0-9]{1,12}(?:\.[0-9]{1,10})?|\.[0-9]{1,10})'
    r'(?:%|bps|[kmbt]|[xhdjs])?')
_SCREENING_METRIC_NAMES = frozenset({'ADX', 'ATR', 'EMA', 'FDV', 'MA', 'MACD', 'MCAP',
    'OBV', 'OI', 'ROC', 'RSI', 'RVOL', 'SMA', 'VWAP'})
_SCREENING_RATIO_NAMES = frozenset({'R:R', 'R/R', 'RR'})
_SCREENING_NUMBERED_REFERENCE = re.compile(r'(?i)(?:RR|SL|TP|TF|MA|OI|TA)[1-9][0-9]?')


def _screening_description_field(field):
    """Admit bounded market measurements without treating tickers as prose."""
    words = re.split(r'[ \t]+', field)
    if not 1 <= len(words) <= 7 or attributed_symbols(field):
        return False
    quantified = any(_SCREENING_METRIC.fullmatch(word) for word in words)
    return all(_SCREENING_METRIC.fullmatch(word) or _SCREENING_NUMBERED_REFERENCE.fullmatch(word)
        or word.upper() == 'TA'
        or quantified and word.upper() in _SCREENING_METRIC_NAMES | _SCREENING_RATIO_NAMES
        or re.fullmatch(r'[^\W\d_]+', word) is not None and re.search(r'[A-Z]{2,}', word) is None
        for word in words)


def _screening_description_scope(scope, selected):
    """Keep a selected coin's descriptive adjective out of the condition check."""
    prefix, separator, line = scope.rpartition('\n')
    # Only a named, already agreed coin with a comma-separated description
    # qualifies. A choice heading or any additional clause stays conditional.
    labels = {symbol for pair in selected for symbol in (pair, pair[:-4])}
    parts = re.split(r'[ \t]+[-–—][ \t]+', line.strip(), maxsplit=1)
    if len(parts) != 2 or parts[0].removeprefix('$').upper() not in labels:
        return scope
    fields = [part.strip() for part in parts[1].removesuffix('.').split(',')]
    if (not 3 <= len(fields) <= 4 or not fields[0].lower().endswith(' alternatif')
            or re.search(r'\b(?:pilihan|opsi|daftar|kandidat|skenario|koin|coin)\s+alternatif\b'
                r'|\balternatif\s*[:=]', prefix, re.I)
            or not all(_screening_description_field(field) for field in fields)
            or re.search(r'\b(?:alternatif|jika|apabila|asalkan|kalau|bila|bersyarat|skenario|'
                r'atau|or|vs|versus|pilih\w*|ganti\w*|pengganti|cadangan|opsi|lain|'
                r'long|short|hold)\b', ' '.join([fields[0][:-len(' alternatif')], *fields[1:]]), re.I)):
        return scope
    return prefix + separator + re.sub(r'\balternatif\b', '', line, flags=re.I)


def _ranked_hold_conditions(scope):
    """Distinguish a conditional HOLD from possible future trades in its rationale."""
    # This path is restricted to an explicit final HOLD with no trade levels.
    # It cannot make a pending LONG or SHORT executable.
    clauses = [part.strip() for part in re.split(r'[;|\n]|[.!?](?=\s|$)', scope) if part.strip()]
    trigger = r'\b(?:jika|apabila|asalkan|bersyarat|alternatif|skenario|if|provided|assuming)\b'
    future_trade = False
    for clause in clauses:
        if not re.search(trigger, clause, re.I) or _future_reassessment_clause(clause):
            continue
        if re.search(r'\bHOLD\b', clause, re.I) or clause.endswith(':'):
            return False
        if re.search(r'\b(?:LONG|SHORT|entry|entri|beli|jual)\b', clause, re.I):
            future_trade = True
        elif clause == clauses[-1]:
            return False
    return future_trade


def _current_hold_with_future_trades(reply, requested):
    """Recognize a present no-entry decision followed by possible future trades."""
    try:
        tail = _public_json_tail(reply, 'ANALYSIS', readable_hold_caveats=True)
        if not tail or not _analysis_hold_summary(tail[0]):
            return False
        scope = _explanation_scope(tail[1], analysis_hold=True)
        if not (_ranked_hold_conditions(scope) and re.search(
                r'(?im)(?:^|\b(?:saat ini|sekarang|tetap|keputusan(?: akhir)?|arah)\s*[:=]?\s*)HOLD\b', scope)):
            return False
        if re.search(r'\b(?:(?:entry|eksekusi|ambil|buka|pasang)\s+(?:posisi\s+)?(?:LONG|SHORT)'
                     r'|(?:LONG|SHORT)\s+(?:sekarang|langsung))\b',
                     scope, re.I):
            return False
        return parse_analysis_reply(reply, requested, readable_hold_caveats=True)['side'] == 'HOLD'
    except ReplyIncomplete:
        return False


def _final_json_analysis(reply, *, readable_hold_caveats=False, entry_sl=False):
    """Project an authored final public summary into the established ABI."""
    tail = _public_json_tail(reply, 'ANALYSIS', readable_hold_caveats=readable_hold_caveats)
    if tail is None:
        return None
    value, prefix = tail
    fields = {'COIN', 'ARAH', 'ENTRY', 'SL'}
    no_target = (entry_sl and value.get('TP') is None or
                 readable_hold_caveats and _analysis_hold_summary(value) and 'TP' not in value)
    keys = ('ENTRY', 'SL') if no_target else ('ENTRY', 'TP', 'SL')
    # An explicit, price-free HOLD for a ranked coin carries no trade levels.
    # Partial price cards and every directional setup still need the full shape.
    compact_hold = (readable_hold_caveats and set(value) == {'COIN', 'ARAH'}
                    and _analysis_hold_summary(value))
    if (not compact_hold and set(value) != fields | {'TP'} and not (no_target and set(value) == fields)
            or type(value['COIN']) is not str or type(value['ARAH']) is not str
            or re.fullmatch(PAIR, value['COIN'], re.I) is None
            or value['ARAH'].upper() not in {'LONG', 'SHORT', 'HOLD'}):
        raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
    direction = value['ARAH'].upper()
    selected = symbol(value['COIN'])
    scope = _explanation_scope(prefix, analysis_hold=readable_hold_caveats and _analysis_hold_summary(value))
    # Retain the existing final-heading boundary: it may supersede older
    # scenarios, but a competing decision/level in this final scope cannot be
    # silently overridden by the machine-readable version of that decision.
    if scope.strip():
        previous = _json_tail(scope)
        if (previous is not None and type(previous[0]) is dict
                and {'COIN', 'ARAH'} <= set(previous[0])
                and not _same_analysis_json(previous[0], value)):
            raise ReplyIncomplete('NEUROBRO_DECISION_CONFLICT')
        try:
            prose = _inline_summary_fields(coin_block(scope, selected))
        except ReplyIncomplete as error:
            if str(error) == 'NEUROBRO_FOREIGN_COIN':
                raise ReplyIncomplete('NEUROBRO_DECISION_CONFLICT') from None
            prose = scope
        try:
            prior_direction = _decision(prose, ('LONG', 'SHORT', 'HOLD'))
        except ReplyIncomplete as error:
            if str(error) == 'NEUROBRO_DECISION_CONFLICT':
                raise
        else:
            if prior_direction != direction:
                raise ReplyIncomplete('NEUROBRO_DECISION_CONFLICT')
        if (entry_sl and direction != 'HOLD' and _pending_trigger(scope)
                or _conditional_json_intro(scope, ('LONG', 'SHORT', 'HOLD'))
                and not (readable_hold_caveats and _analysis_hold_summary(value)
                         and _ranked_hold_conditions(scope))):
            raise ReplyIncomplete('NEUROBRO_SETUP_CONDITIONAL')
    if direction == 'HOLD':
        if not compact_hold and any(value[key] is not None for key in keys):
            raise ReplyIncomplete('NEUROBRO_DECISION_CONFLICT')
        return 'COIN: ' + value['COIN'] + '\nARAH: HOLD'
    levels = {}
    for key in keys:
        price = value[key]
        if type(price) not in (str, Decimal):
            raise ReplyIncomplete('NEUROBRO_LEVEL_INCOMPLETE')
        levels[key] = format(price, 'f') if type(price) is Decimal else price
        if not re.fullmatch(r'\d{1,32}(?:[.,]\d{1,24})?', levels[key]):
            raise ReplyIncomplete('NEUROBRO_LEVEL_AMBIGUOUS')
        if scope.strip():
            names = {'ENTRY': ('ENTRY', 'LIMIT ENTRY', 'ENTRY LIMIT', 'ENTRY_PRICE'),
                'TP': ('TP', 'TAKE PROFIT', 'TAKE_PROFIT'),
                'SL': ('SL', 'STOP LOSS', 'STOP_LOSS')}[key]
            if re.search(r'(?:^|[;|\n])\s*(?:' + '|'.join(names) + r')\s*[:=]', prose, re.I):
                if Decimal(_level(prose, names)) != Decimal(levels[key].replace(',', '.')):
                    raise ReplyIncomplete('NEUROBRO_DECISION_CONFLICT')
    return ('COIN: ' + value['COIN'] + '\nARAH: ' + direction + '\n'
        + '\n'.join(key + ': ' + levels[key] for key in keys))


def analysis_coin_block(reply, requested, *, readable_hold_caveats=False):
    summary = _final_json_analysis(reply, readable_hold_caveats=readable_hold_caveats)
    return coin_block(reply if summary is None else summary, requested)


def parse_analysis_reply(reply, requested, *, readable_hold_caveats=False, entry_sl=False):
    summary = _final_json_analysis(reply, readable_hold_caveats=readable_hold_caveats, entry_sl=entry_sl)
    block = coin_block(reply if summary is None else summary, requested)
    if _TECHNICAL.search(block):
        raise ReplyIncomplete('NEUROBRO_INPUT_UNREADABLE')
    block = _inline_summary_fields(block)
    decision = _decision(block, ('LONG', 'SHORT', 'HOLD'))
    fields = {'symbol': requested, 'side': decision, 'entry_price': None,
        'limit_entry': None, 'stop_loss': None, 'take_profit': None, 'risk_reward': None}
    if decision == 'HOLD':
        return fields
    # Conditional alternatives are not an active order. Ask for a final summary.
    if (entry_sl and _pending_trigger(block)
            or re.search(r'\b(?:jika|apabila|bersyarat|alternatif|skenario)\b', block, re.I)):
        raise ReplyIncomplete('NEUROBRO_SETUP_CONDITIONAL')
    entry = _level(block, ('ENTRY', 'LIMIT ENTRY', 'ENTRY LIMIT', 'ENTRY_PRICE'))
    stop = _level(block, ('SL', 'STOP LOSS', 'STOP_LOSS'))
    # The four-key contract is allowed only for a source-bound ranked request
    # and an explicit final JSON. Preserve the nullable wire fields as absent.
    if entry_sl and summary is not None and '\nTP: ' not in summary:
        e, sl = map(Decimal, (entry, stop))
        if not (sl < e if decision == 'LONG' else e < sl):
            raise ReplyIncomplete('NEUROBRO_LEVEL_ORDER_INVALID')
        fields.update(entry_price=entry, limit_entry=entry, stop_loss=stop)
        return fields
    target = _level(block, ('TP', 'TAKE PROFIT', 'TAKE_PROFIT'))
    e, sl, tp = map(Decimal, (entry, stop, target))
    if not (sl < e < tp if decision == 'LONG' else tp < e < sl):
        raise ReplyIncomplete('NEUROBRO_LEVEL_ORDER_INVALID')
    # Descriptive ratio only. Quantity, costs and execution TP belong to Risk
    # Manager, which may normalize TP without asking Neurobro to approve it.
    ratio = abs(tp - e) / abs(e - sl)
    fields.update(entry_price=entry, limit_entry=entry, stop_loss=stop,
        take_profit=target, risk_reward=float(ratio))
    return fields


_TRADE_SIDE = re.compile(r'\b(?:LONG|SHORT)\b', re.I)
_REJECTED_DIRECTION = re.compile(
    r'(?:LONG|SHORT)\s+(?:belum\s+terkonfirmasi|'
    r'(?:(?:sekarang|langsung|saat ini)\s+)?'
    r'(?:di sekitar\s+\d+(?:[.,]\d+)*\s+)?(?:juga\s+)?'
    r'(?=[^,]*\bberisiko\b)(?:berisiko\s+)?mengejar\s+(?:penurunan|kenaikan|breakdown|breakout)'
    r'(?:\s+dan\s+(?:berisiko\s+)?(?:kena|tersapu)\s+(?:rebound\s+)?wick)?'
    r'(?:,\s*sementara\s+[^,]+\s+belum\s+mengonfirmasi\s+\w+)?)', re.I)
_UNCONFIRMED_DIRECTION = re.compile(
    r'(?:[^,]+\s+memberi peluang\s+[^,]+,\s*(?:tetapi|namun)\s+)?'
    r'belum cukup untuk\s+(?:LONG|SHORT)', re.I)
_PRESENT_ENTRY_COMMAND = re.compile(
    r'\b(?:entry|entri|masuk|buka|ambil|eksekusi|lakukan|beli|jual|lanjutkan|tetap|'
    r'rekomendasikan|sarankan|buy|sell)\b', re.I)
_WAITING_DIRECTION = re.compile(
    r'\b(?:dapat memberi konfirmasi|baru membuka pertimbangan|sebelum mempertimbangkan)'
    r'\s+(?:LONG|SHORT)\s*$', re.I)


def _non_entry_direction_clause(clause):
    """Recognize a rejected entry or a direction awaiting a market trigger."""
    clause = clause.strip()
    if _PRESENT_ENTRY_COMMAND.search(clause):
        return False
    if len(_TRADE_SIDE.findall(clause)) == 1 and (
            _REJECTED_DIRECTION.fullmatch(clause) or _UNCONFIRMED_DIRECTION.fullmatch(clause)):
        return True
    if not re.match(r'tunggu\s+', clause, re.I):
        return False
    return all(len(_TRADE_SIDE.findall(part)) == 1 and _WAITING_DIRECTION.search(part)
               for part in re.split(r',\s*sedangkan\s+', clause, flags=re.I))


def author_market_hold(reply, requested, *, readable_hold_caveats=False):
    """Prove a present authored HOLD without vetoing future market scenarios.

    Parsing still owns the current coin/final-summary, input and direction
    conflict checks. A condition attached to the direction (or leading into it)
    is not a final decision. A later sentence about a possible future entry is
    distinct from the author's current no-entry decision.
    """
    if not isinstance(reply, str) or not isinstance(requested, str):
        return False
    try:
        if parse_analysis_reply(reply, requested, readable_hold_caveats=readable_hold_caveats)['side'] != 'HOLD':
            return False
        tail = _public_json_tail(reply, 'ANALYSIS', readable_hold_caveats=readable_hold_caveats)
        if tail is not None:
            # JSON is another presentation of the authored decision, not
            # proof that contrary unlabelled prose can be discarded. Keep
            # ambiguous present direction cues with the existing semantic
            # review; clear HOLD and separate future reassessment stay final.
            scope = _explanation_scope(tail[1], analysis_hold=readable_hold_caveats and _analysis_hold_summary(tail[0]))
            for clause in re.split(r'[;|\n]|[.!?](?=\s|$)', scope):
                if (_TRADE_SIDE.search(clause) and not _future_reassessment_clause(clause)
                        and not _non_entry_direction_clause(clause)):
                    return False
        block = _inline_summary_fields(analysis_coin_block(reply, requested, readable_hold_caveats=readable_hold_caveats))
    except ReplyIncomplete:
        return False
    # A final coin-qualified summary is stronger than an earlier narrative
    # direction in this same reply. Full input/conflict checks above still run
    # before selecting this positive authored boundary.
    summaries = [match for match in re.finditer(r'^\s*Ringkasan(?:\s+(?:akhir|final|aktif))?\s*[:=]\s*'
        + _COIN_LABEL + r'\$?(' + PAIR + r')\b', block, re.I | re.M)
        if symbol(match.group(1)) == requested]
    if summaries:
        block = block[summaries[-1].start():]
    # These are the same direction presentations accepted by _decision. Keep
    # offsets in the authored current block; do not search chat history or
    # turn a model's HOLD token into analyst authority.
    labelled = list(re.finditer(r'(?:^|[;|\n])\s*(?:ARAH|POSISI|KEPUTUSAN|STATUS|SETUP)'
        r'(?:\s+(?:AKHIR|FINAL|AKTIF))?\s*[:=]\s*HOLD\b', block, re.I))
    plain = list(re.finditer(r'^\s*(?:' + PAIR + r'\s*(?:[-—:|]\s*|\s+))?'
        r'HOLD(?=\s*(?:[.!]|$))', block, re.I | re.M))
    pipes = []
    for match in re.finditer(r'^\s*(?:Ringkasan(?:\s+(?:akhir|final|aktif))?\s*[:=]\s*)?'
            + _COIN_LABEL + r'\$?' + PAIR + r'(?:[ \t]+Perpetual)?\s*\|([^\n]*)', block, re.I | re.M):
        for cell in re.finditer(r'(?:^|\|)\s*HOLD\s*(?=\||$)', match.group(1), re.I):
            pipes.append((match.start(1) + cell.start(), match.start(1) + cell.end()))
    directions = [(match.start(), match.end()) for match in [*labelled, *plain]] + pipes
    if not directions:
        return False
    text = block if summaries else clean(reply)
    final = list(_FINAL.finditer(text))
    if final:
        text = text[final[-1].start():]
    final_heading = r'\s*(?:(?:ringkasan|keputusan|setup)\s+(?:akhir|final|aktif)\s*:?)?\s*'
    headers = sorted(match.start() for pattern in (_COIN, _COIN_HEADING)
        for match in pattern.finditer(text))
    if headers and not re.fullmatch(final_heading, text[:headers[0]], re.I):
        return False
    first = min(start for start, _ in directions)
    summaries = list(re.finditer(r'^\s*Ringkasan(?:\s+(?:akhir|final|aktif))?\s*[:=]',
        block[:first], re.I | re.M))
    scope = summaries[-1].end() if summaries else 0
    preamble = block[scope:first]
    # A coin/final-summary heading is positive scope. Arbitrary prose leading
    # into HOLD, including an unfamiliar conditional phrase, stays with Mini.
    heading = (final_heading + r'(?:(?:Ringkasan\s*[:=]?\s*)?(?:'
        + _COIN_LABEL + r')?\$?' + PAIR + r'(?:[ \t]+Perpetual)?\s*\|?)?\s*')
    if not re.fullmatch(heading, preamble, re.I):
        return False
    for _, end in directions:
        # Only the exact present direction is authoritative here. Reasons and
        # unfamiliar inline wording are interpreted by the existing dialogue;
        # a separate future clause after punctuation/newline remains separate.
        suffix = re.split(r'[;|\n]|[.!](?=\s|$)', block[end:], maxsplit=1)[0]
        if not re.fullmatch(r'\s*(?:sekarang|(?:untuk\s+)?saat\s+ini)?\s*', suffix, re.I):
            return False
    return True


def _screening_strong_final(text):
    strong = (_FINAL.search(text) is not None or _SCREENING_PICK.search(text) is not None
        or re.search(r'^[ \t]*(?:(?:COIN|KOIN)[ \t]+YANG[ \t]+DIPILIH|PILIHAN COIN|COIN PILIHAN)'
            r'(?:[ \t]*\([12]\))?[ \t]*[:=][ \t]*$', text, re.I | re.M) is not None)
    labels = list(re.finditer(r'^[ \t]*(?:COIN|KOIN)[ \t]*[:=][ \t]*[^\n]+', text, re.I | re.M))
    if len(labels) == 1 and labels[0].start() == 0:
        tail = text[labels[0].end():]
        competing = re.search(r'\b(?:pilihan|rekomendasi|daftar)[ \t]+(?:akhir|final)\b|\bYANG[ \t]+DIPILIH\b', tail, re.I)
        strong = strong or competing is None
    return strong


def _screening_explicit_alias_conflict(scope, selected):
    """Compare explicit final fields, never ticker mentions in their reasons.

    Actual Mini/source verification already owns the interpretation. This only
    preserves the contradiction guard for labelled cashtags and old indexed
    examples that the strict pair parser cannot read.
    """
    indexed_pair = r'([A-Z0-9]{1,20})_USDT_([0-9]+)'
    identity = r'(?:\$?' + indexed_pair + r'|\$?' + PAIR + r'|\$[A-Z0-9]{1,20})'
    choices = identity + r'(?:[ \t]*(?:,|&|\bdan\b)[ \t]*' + identity + r')?'
    label = r'(?:COIN|KOIN|PILIHAN COIN|COIN PILIHAN)(?:[ \t]*\([12]\))?[ \t]*[:=]'
    final = r'(?:ringkasan|keputusan|setup)[ \t]+(?:akhir|final|aktif)'

    def identities(body):
        clause = re.split(r';|[ \t]+(?:karena|[-—])[ \t]+', body, maxsplit=1, flags=re.I)[0].strip()
        clause = re.sub(r'[.!]$', '', clause).strip()
        return [match[0] for match in re.finditer(identity, clause, re.I)] if re.fullmatch(choices, clause, re.I) else None

    def compare(tokens):
        authored = []
        for position, token in enumerate(tokens, start=1):
            plain = token.removeprefix('$')
            indexed = re.fullmatch(indexed_pair, plain, re.I)
            if indexed is not None:
                if indexed[2] != str(position):
                    raise ReplyIncomplete('NEUROBRO_SCREENING_DECISION_CONFLICT')
                authored.append(indexed[1].upper() + 'USDT')
                continue
            if re.fullmatch(PAIR, plain, re.I):
                authored.append(symbol(plain))
                continue
            base = plain.upper()
            if re.fullmatch('[0-9]+[KMBT]?', base):
                return  # A money amount is not a source coin identity.
            matches = [pair for pair in selected if pair[:-4] == base]
            if len(matches) != 1:
                raise ReplyIncomplete('NEUROBRO_SCREENING_DECISION_CONFLICT')
            authored.append(matches[0])
        if authored != selected:
            raise ReplyIncomplete('NEUROBRO_SCREENING_DECISION_CONFLICT')

    # Complete explicit clauses are independent finals. Read the choice part
    # only, without consuming any comparison/reason after its clear boundary.
    clauses = final + r'[ \t]*[:=]|pilihan[ \t]+(?:akhir|final)[ \t]+saya[ \t]+'
    for match in re.finditer(r'^[ \t]*(?:' + clauses + r')[ \t]*([^\n]+)', scope, re.I | re.M):
        tokens = identities(match[1])
        if tokens:
            compare(tokens)

    # Aggregate adjacent COIN fields/identity rows in their explicitly named
    # final selection section. A later reason or comparison section ends it.
    lines = scope.strip().splitlines()
    if lines and re.fullmatch(final + r'[ \t]*:?', lines[0].strip(), re.I):
        lines = lines[1:]
    picks = [index for index, line in enumerate(lines) if _SCREENING_PICK.fullmatch(line)
        or re.fullmatch(r'[ \t]*(?:COIN|KOIN)[ \t]+YANG[ \t]+DIPILIH[ \t]*[:=]?[ \t]*', line, re.I)]
    sections = [(lines, False)] if _screening_strong_final(scope) else []
    sections.extend((lines[index + 1:], True) for index in picks)
    for section, named in sections:
        tokens = []
        for line in section:
            if not line.strip():
                continue
            field = re.fullmatch(r'[ \t]*' + label + r'[ \t]*(.+)', line, re.I)
            row = identities(field[1] if field else line) if field or named else None
            if row is None:
                break
            tokens.extend(row)
        if tokens:
            compare(tokens)


def _screening_public_summary(value, prefix, *, semantic_symbols=None):
    """Validate an authored summary; aliases require the actual Mini reading.

    The caller first validates the Mini receipt and independent source
    attribution. This helper only compares a bare base with those already
    admitted USDT pairs, without rewriting the analyst reply or its hashes.
    The deterministic/public parser never supplies this capability.
    """
    if set(value) != {'SYMBOLS'} or type(value['SYMBOLS']) is not list:
        raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
    selected = []
    for position, choice in enumerate(value['SYMBOLS'], start=1):
        if type(choice) is not str:
            raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
        if re.fullmatch(PAIR, choice, re.I) is not None:
            selected.append(symbol(choice))
            continue
        # A public quote separator is presentation only after the actual
        # Mini/source checks have already admitted that exact USDT pair.
        # The old prompt used SIMBOL_USDT_1 and SIMBOL_USDT_2. Recognize
        # that exact item suffix only in its own position.
        spelling = choice.strip().upper()
        matches = ([pair for pair in semantic_symbols
            if spelling in (pair, pair[:-4], pair[:-4] + '_USDT', f'{pair[:-4]}_USDT_{position}')]
            if semantic_symbols is not None else [])
        if len(matches) != 1:
            raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
        selected.append(matches[0])
    if not 1 <= len(selected) <= 2 or len(selected) != len(set(selected)):
        raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
    scope = _explanation_scope(prefix, screening=True)
    # Compare explicit prior decisions using the same whole-token quote
    # presentation. This validation-only view never changes source bytes or
    # supplies attribution/selection authority to the deterministic parser.
    comparison_scope = (re.sub(r'(?<![A-Z0-9_])([A-Z0-9]{1,20})_USDT(?![A-Z0-9_])',
        r'\1USDT', scope, flags=re.I) if semantic_symbols is not None else scope)
    if scope.strip():
        # A comparison table is not another final choice. Preserve the same
        # prefix/conditional checks for both full pairs and semantic aliases.
        prior_json = _json_tail(comparison_scope)
        prior_summary = (prior_json is not None and type(prior_json[0]) is dict
            and 'SYMBOLS' in prior_json[0])
        if _screening_strong_final(comparison_scope) or prior_summary:
            try:
                previous = (_screening_public_summary(*prior_json, semantic_symbols=semantic_symbols)
                    if semantic_symbols is not None and prior_summary else parse_screening_reply(comparison_scope))
            except ReplyIncomplete as error:
                if semantic_symbols is not None and prior_summary or str(error) in (
                        'NEUROBRO_SCREENING_AMBIGUOUS', 'NEUROBRO_SCREENING_DECISION_CONFLICT'):
                    raise
            else:
                if previous['symbols'] != selected:
                    raise ReplyIncomplete('NEUROBRO_SCREENING_DECISION_CONFLICT')
        if semantic_symbols is not None:
            _screening_explicit_alias_conflict(comparison_scope, selected)
        conditional_scope = (_screening_description_scope(comparison_scope, selected)
            if semantic_symbols == selected else comparison_scope)
        if _conditional_json_intro(conditional_scope, ('LONG', 'SHORT', 'HOLD')):
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
    return {'symbols': selected}


def parse_screening_reply(reply):
    structured = _public_json_tail(reply, 'SCREENING')
    if structured is not None:
        return _screening_public_summary(*structured)
    text = clean(reply)
    final = list(_FINAL.finditer(text))
    if final:
        text = text[final[-1].end():].strip()
    named = sorted([*re.finditer(r'^[ \t]*(?:COIN|KOIN)[ \t]+YANG[ \t]+DIPILIH'
        r'[ \t]*[:=][ \t]*$', text, re.I | re.M), *_SCREENING_PICK.finditer(text)],
        key=lambda heading: heading.start())
    if named:
        if len(named) != 1:
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        heading = named[0]
        selected = _screening_named_choices(text[heading.end():])
        prefix = text[:heading.start()].strip()
        # A separate explicit selection cannot silently disagree with this
        # summary. Bare tickers in an earlier market table supply no identity.
        if re.search(r'^[ \t]*(?:COIN|KOIN|PILIHAN COIN|COIN PILIHAN)'
                r'(?:[ \t]*\(([12])\))?[ \t]*[:=]', prefix, re.I | re.M):
            if parse_screening_reply(prefix)['symbols'] != selected:
                raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        # A condition immediately introducing the list is not a final choice.
        if re.search(r'\b(?:jika|apabila|bersyarat|alternatif)\b',
                prefix.rsplit('\n\n', 1)[-1], re.I):
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        return {'symbols': selected}
    labels = list(re.finditer(r'^[ \t]*(?:COIN|KOIN|PILIHAN COIN|COIN PILIHAN)'
        r'(?:[ \t]*\(([12])\))?[ \t]*[:=][ \t]*([^\n]*)$', text, re.I | re.M))
    if not labels:
        raise ReplyIncomplete('NEUROBRO_SCREENING_INCOMPLETE')
    result = []
    for index, label in enumerate(labels):
        count, content = label.groups()
        if not content:
            # The native renderer preserves table columns as tabs. Read only
            # the explicitly labelled selection table's coin column, never
            # pairs mentioned in its reasons, comparisons or earlier prose.
            end = labels[index + 1].start() if index + 1 < len(labels) else len(text)
            section = text[label.end():end]
            if re.search(r'\b(?:jika|apabila|bersyarat|alternatif)\b',
                    text[:label.start()].strip().rsplit('\n\n', 1)[-1], re.I):
                raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
            first = section.strip().splitlines()[0] if section.strip() else ''
            table = re.match(r'^(?:COIN|KOIN|SYMBOL|SIMBOL)(?:\t|[ \t]*\||$)', first.strip('|').strip(), re.I)
            selected = _screening_table(section) if table else _screening_named_choices(section)
            if count is not None and len(selected) != int(count):
                raise ReplyIncomplete('NEUROBRO_SCREENING_COUNT_MISMATCH')
            result.extend(selected)
            continue
        # Do not extract pairs from comparison prose or a conditional choice.
        if re.search(r'\b(?:dibanding|alternatif|jika|apabila|atau)\b', content, re.I):
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        pairs = [symbol(match.group(1)) for match in _PAIR.finditer(content)]
        if not pairs:
            raise ReplyIncomplete('NEUROBRO_SCREENING_INCOMPLETE')
        if count is not None and len(pairs) != int(count):
            raise ReplyIncomplete('NEUROBRO_SCREENING_COUNT_MISMATCH')
        result.extend(pairs)
    if not 1 <= len(result) <= 2 or len(result) != len(set(result)):
        raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
    return {'symbols': result}


def _screening_json_choices(reply, *, semantic_symbols=None):
    """Recognize explicit authored coin fields, never prices or comparisons."""
    # The public final object may follow an explanation without a heading.
    # Keep the complete original prefix: trimming its final heading first can
    # hide an authored same-line choice. Aliases are available only after the
    # actual Mini/source validation in screening_interpretation.
    tail = _json_tail(reply.strip(), preserve_keys=True)
    if tail is not None and type(tail[0]) is dict and 'SYMBOLS' in tail[0]:
        structured = _public_json_tail(reply, 'SCREENING')
        return _screening_public_summary(*structured, semantic_symbols=semantic_symbols)['symbols']
    text=reply.strip();final=list(_FINAL.finditer(text))
    if final:text=text[final[-1].end():].strip()
    fences=list(re.finditer(r'```(?:json)?[ \t]*\n?([\s\S]*?)\n?```',text,re.I))
    blocks=[match[1].strip()for match in fences]if fences else[text]
    found=[]
    def unique(items):
        value={}
        for key,item in items:
            key=key.upper()
            if key in value:raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
            value[key]=item
        return value
    for block in blocks:
        if not block.startswith(('{','[')):continue
        try:value=json.loads(block,object_pairs_hook=unique,
            parse_constant=lambda _:(_ for _ in()).throw(ValueError()))
        except(ValueError,TypeError,AttributeError):raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')from None
        if type(value)is dict and type(value.get('SYMBOLS'))is list:choices=value['SYMBOLS']
        elif type(value)is dict and type(value.get('COIN'))is str:choices=[value['COIN']]
        elif type(value)is list and value and all(type(item)is dict and type(item.get('COIN'))is str for item in value):
            choices=[item['COIN']for item in value]
        else:continue
        selected=[]
        for choice in choices:
            match=re.fullmatch('('+PAIR+r')(?:[ \t]+Perpetual)?',choice.strip(),re.I)if type(choice)is str else None
            if match is None:raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
            selected.append(symbol(match[1]))
        if not 1<=len(selected)<=2 or len(set(selected))!=len(selected):
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        found.append(selected)
    if found and any(value!=found[-1]for value in found):
        raise ReplyIncomplete('NEUROBRO_SCREENING_DECISION_CONFLICT')
    return found[-1]if found else None


def screening_interpretation(reply, payload, request, response, turns):
    """Use the actual Mini reading of a source-bound screening conversation.

    This projects only chosen coin identities. It never supplies a price,
    changes the analyst reply, or replaces a CLARIFY/HOLD with a selection.
    Native receipt ownership and the live Binance catalog remain caller guards.
    """
    def need(value,code='NEUROBRO_SCREENING_INTERPRETATION_UNVERIFIED'):
        if not value:raise ReplyIncomplete(code)
    digest=lambda value:hashlib.sha256(json.dumps(value,sort_keys=True,
        separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()).hexdigest()
    need(type(reply)is str and type(payload)is dict and type(request)is dict
        and type(response)is dict and type(turns)is list and bool(turns))
    need(all(type(row)is dict and type(row.get('text'))is str for row in turns))
    need(type(payload.get('operation'))is str and type(payload.get('request_sha256'))is str
        and re.fullmatch('[a-f0-9]{64}',payload['request_sha256']))
    schema=payload.get('output_schema',{})
    need(type(schema)is dict and schema.get('required')==['symbols'])
    reply_sha=hashlib.sha256(reply.encode()).hexdigest()
    need(request.get('schema_version')==1 and type(request.get('schema_version'))is int
        and request.get('gate')=={'robot_on':True,'native_dispatch_verified':True}
        and all(type(flag)is bool for flag in request['gate'].values())
        and request.get('phase')=='SCREENING'and request.get('market_context')is None
        and request.get('reply')==reply and request.get('reply_sha256')==reply_sha
        and turns[-1].get('text')==reply and turns[-1].get('complete')is True)
    expected=digest(dict(operation=payload.get('operation'),request_sha256=payload.get('request_sha256'),
        reply_sha256=reply_sha,phase='SCREENING',transcript_sha256=digest(turns)))
    need(request.get('request_id')==expected)
    # Both callers already validate their actual Mini receipt. Keep this pure
    # shared projection usable by the worker without importing a model runtime.
    need(response.get('schema_version')==1 and type(response.get('schema_version'))is int
        and response.get('ok')is True and response.get('authority')=='DIALOGUE_CONTROL_ONLY'
        and response.get('trading_authority')is False
        and response.get('reason')=='DIALOGUE_DECISION'
        and all(response.get(key)==request.get(key)for key in('request_id','conversation_id','phase','reply_sha256'))
        and type(response.get('decision'))is dict)
    decision=response['decision']
    need(set(decision)=={'action','symbols','question'}and type(decision['symbols'])is list
        and 1<=len(decision['symbols'])<=2 and all(type(s)is str for s in decision['symbols'])
        and len(decision['symbols'])==len(set(decision['symbols'])))
    need(decision['action']=='SCREENING'and response['needs_followup']is False
        and decision['question']=='','NEUROBRO_SCREENING_INTERPRETATION_INCOMPLETE')
    selected=list(decision['symbols'])
    limits=schema.get('properties',{}).get('symbols',{})
    minimum,maximum=limits.get('minItems',1),limits.get('maxItems',2)
    need(type(minimum)is int and type(maximum)is int and 1<=minimum<=maximum<=2,
        'NEUROBRO_SCHEMA_UNVERIFIED')
    need(minimum<=len(selected)<=maximum,'NEUROBRO_SCREENING_COUNT_MISMATCH')
    pattern=limits.get('items',{}).get('pattern',r'^[A-Z0-9]{2,18}USDT$')
    need(type(pattern)is str and all(re.fullmatch(pattern,value)for value in selected),
        'NEUROBRO_SCREENING_INTERPRETATION_UNVERIFIED')
    mentioned=attributed_symbols(reply)
    for choice in selected:
        base=choice[:-4]
        # Match the established Mini standalone-cashtag attribution contract;
        # dollar amounts and compound foreign pairs do not name a USDT coin.
        if not re.fullmatch('[0-9]+[KMBT]?',base)and re.search(
                r'''(?:^|(?<=[\s,;:!?()\[\]{}*'"`]))\$(?ai:'''+re.escape(base)
                +r''')(?=\.?(?:$|[\s,;:!?()\[\]{}*'"`]))''',reply):
            mentioned.add(choice)
    need(set(selected)<=mentioned,'NEUROBRO_SCREENING_INTERPRETATION_UNVERIFIED')
    context=payload.get('context')or{}
    need(type(context)is dict,'NEUROBRO_SCHEMA_UNVERIFIED')
    if 'requested_count'in context:
        need(type(context['requested_count'])is int and len(selected)==context['requested_count'],
            'NEUROBRO_SCREENING_COUNT_MISMATCH')
    excluded=context.get('excluded_symbols',[])
    need(type(excluded)is list and all(type(value)is str for value in excluded),
        'NEUROBRO_SCHEMA_UNVERIFIED')
    need(not set(selected).intersection(excluded),'NEUROBRO_SCREENING_EXCLUDED_SYMBOL')
    # An already unambiguous explicit final choice must not be contradicted.
    # Failure to fit a local text layout is not a second semantic decision:
    # Mini has read the original paragraph/table/JSON and identified its choices.
    text=clean(reply)
    strong_final = _screening_strong_final(text)
    try:explicit=parse_screening_reply(reply)if strong_final else None
    except ReplyIncomplete:explicit=None
    # Screening approves coin identities, not a model's ordering of the same
    # distinct choices. Keep the sealed Mini order/result unchanged; native
    # receipt validation still requires that exact output and author source.
    if explicit is not None:
        need(set(explicit['symbols'])==set(selected),'NEUROBRO_SCREENING_DECISION_CONFLICT')
    structured=_screening_json_choices(reply, semantic_symbols=selected)
    if structured is not None:
        need(set(structured)==set(selected),'NEUROBRO_SCREENING_DECISION_CONFLICT')
    return {'symbols':selected}


def _screening_named_choices(block, *, details=False):
    """Read explicit pair identities from a labelled human selection list."""
    row = re.compile(r'^[ \t]*(?:\$?([A-Z0-9]{1,20})[ \t]*:[ \t]*)?'
        r'\$?(' + PAIR + r')(?:[ \t]+Perpetual)?'
        r'(?:[ \t]+[-—][ \t]+([^\n]+))?[ \t]*$', re.I)
    selected = []; reasons = []
    lines = block.splitlines()
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        match = row.fullmatch(line)
        if match is None:
            if not selected:
                raise ReplyIncomplete('NEUROBRO_SCREENING_INCOMPLETE')
            if (re.search(r'\b(?:jika|apabila|bersyarat|alternatif)\b', line, re.I)
                    or (re.match(r'^[ \t]*\$?[A-Z0-9]{1,20}[ \t]*:', line, re.I)
                        and _PAIR.search(line))
                    or _PAIR.match(line.strip().removeprefix('$'))):
                raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
            # Do not conceal another selection after an intervening paragraph.
            remainder = '\n'.join(lines[index:])
            if any(row.fullmatch(item) for item in lines[index + 1:]) or re.search(
                    r'^[ \t]*(?:COIN|KOIN|PILIHAN COIN|COIN PILIHAN)'
                    r'(?:[ \t]*\([12]\))?[ \t]*[:=]', remainder, re.I | re.M):
                raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
            break
        base, pair, reason = match.groups()
        choice = symbol(pair)
        if (base is not None and (base.upper() if base.upper().endswith('USDT')
                else base.upper() + 'USDT') != choice):
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        if reason and (re.search(r'\b(?:dibanding|alternatif|jika|apabila|atau|bersyarat|skenario)\b', reason, re.I)
                or attributed_symbols(reason) - {choice}):
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        selected.append(choice)
        reasons.append(reason)
    if not 1 <= len(selected) <= 2 or len(selected) != len(set(selected)):
        raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
    return (selected, reasons) if details else selected


def fully_excluded_screening_selection(reply, context):
    """Read a definitive final whose every choice is already locally excluded."""
    if (type(reply) is not str or screening_input_unreadable(reply) or type(context) is not dict
            or type(context.get('requested_count')) is not int
            or type(context.get('excluded_symbols')) is not list
            or not all(type(item) is str for item in context['excluded_symbols'])):
        return None
    try:
        summary = _public_json_tail(reply, 'SCREENING')
        if summary is None:
            return None
        selected = _screening_public_summary(*summary)['symbols']
        _screening_explicit_alias_conflict(summary[1], selected)
    except ReplyIncomplete:
        return None
    if (len(selected) == context['requested_count'] and set(selected) <= set(context['excluded_symbols'])
            and not screening_market_hold(reply, selected)):
        return selected
    return None


def screening_market_hold(reply, selected):
    """Only explicit final per-coin HOLD rows make every selected coin held."""
    try:
        text = clean(reply)
        if screening_input_unreadable(text) or parse_screening_reply(text)['symbols'] != selected:
            return False
        headings = sorted([*re.finditer(r'^[ \t]*(?:(?:COIN|KOIN)(?:[ \t]+YANG[ \t]+DIPILIH)?|PILIHAN COIN|COIN PILIHAN)'
            r'(?:[ \t]*\([12]\))?[ \t]*[:=][ \t]*$', text, re.I | re.M), *_SCREENING_PICK.finditer(text)],
            key=lambda heading: heading.start())
        if not headings:
            return False
        choices, reasons = _screening_named_choices(text[headings[-1].end():], details=True)
    except ReplyIncomplete:
        return False
    return choices == selected and all(type(reason) is str
        and re.match(r'^HOLD\b', reason, re.I)
        and not re.search(r'\b(?:LONG|SHORT|jika|apabila|bersyarat|alternatif|skenario)\b', reason, re.I)
        for reason in reasons)


def _screening_table(block):
    lines = block.strip().splitlines()
    if not lines:
        raise ReplyIncomplete('NEUROBRO_SCREENING_INCOMPLETE')

    def cells(line):
        return [cell.strip() for cell in re.split(r'\t|\|', line.strip().strip('|'))]

    if cells(lines[0])[0].upper() not in {'COIN', 'KOIN', 'SYMBOL', 'SIMBOL'}:
        raise ReplyIncomplete('NEUROBRO_SCREENING_INCOMPLETE')
    selected = []
    for line in lines[1:]:
        if not line.strip():
            break  # A later paragraph is not another selection-table row.
        row = cells(line)
        if all(re.fullmatch(r':?-{3,}:?', cell) for cell in row):
            continue  # Markdown separator; the native DOM renderer omits it.
        value = row[0]
        match = re.fullmatch(r'(?:\$([A-Z0-9]{1,20})[ \t]+\((' + PAIR
            + r')\)|(' + PAIR + r'))', value, re.I)
        if match is None:
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        base, named, direct = match.groups()
        choice = symbol(named or direct)
        if base is not None and base.upper() + 'USDT' != choice:
            raise ReplyIncomplete('NEUROBRO_SCREENING_AMBIGUOUS')
        selected.append(choice)
    if not selected:
        raise ReplyIncomplete('NEUROBRO_SCREENING_INCOMPLETE')
    return selected


def parse_pending_reply(reply, requested):
    structured = _public_json_tail(reply, 'PENDING_REVIEW')
    if structured is not None:
        value, prefix = structured
        if (set(value) != {'COIN', 'KEPUTUSAN'} or type(value['COIN']) is not str
                or re.fullmatch(PAIR, value['COIN'], re.I) is None
                or type(value['KEPUTUSAN']) is not str
                or value['KEPUTUSAN'].upper() not in ('TAHAN', 'BATALKAN')):
            raise ReplyIncomplete('NEUROBRO_JSON_SUMMARY_INVALID')
        if symbol(value['COIN']) != requested:
            raise ReplyIncomplete('NEUROBRO_FOREIGN_COIN')
        decision = value['KEPUTUSAN'].upper()
        scope = _explanation_scope(prefix)
        if scope.strip():
            prior_json = _json_tail(scope)
            prior_json = (prior_json if prior_json is not None and type(prior_json[0]) is dict
                and {'COIN', 'KEPUTUSAN'} <= set(prior_json[0]) else None)
            try:
                block = coin_block(scope, requested)
            except ReplyIncomplete as error:
                if str(error) == 'NEUROBRO_FOREIGN_COIN':
                    raise
                block = scope
            try:
                prior = (parse_pending_reply(scope, requested) if prior_json is not None
                    else _decision(block, ('TAHAN', 'BATALKAN')))
            except ReplyIncomplete as error:
                if str(error) in ('NEUROBRO_DECISION_CONFLICT', 'NEUROBRO_REVIEW_CONDITIONAL'):
                    raise
            else:
                if prior != decision:
                    raise ReplyIncomplete('NEUROBRO_DECISION_CONFLICT')
            if _conditional_json_intro(scope, ('TAHAN', 'BATALKAN')):
                raise ReplyIncomplete('NEUROBRO_REVIEW_CONDITIONAL')
        return decision
    block = coin_block(reply, requested)
    if _TECHNICAL.search(block):
        raise ReplyIncomplete('NEUROBRO_INPUT_UNREADABLE')
    if re.search(r'\b(?:jika|apabila|bersyarat|alternatif)\b', block, re.I):
        raise ReplyIncomplete('NEUROBRO_REVIEW_CONDITIONAL')
    return _decision(block, ('TAHAN', 'BATALKAN'))


def parse_reply_for_payload(reply, payload):
    """One shared natural projection for browser and worker receipt validators.

    The outer authenticated receipt still verifies operation, marker, raw reply
    hash and chart witnesses. An order reference is internal caller metadata;
    it is never fabricated as if Neurobro had printed a hash in its answer.
    """
    if type(payload) is not dict or type(payload.get('output_schema')) is not dict:
        raise ReplyIncomplete('NEUROBRO_SCHEMA_UNVERIFIED')
    required = payload['output_schema'].get('required')
    if type(required) is not list or not all(type(key) is str for key in required):
        raise ReplyIncomplete('NEUROBRO_SCHEMA_UNVERIFIED')
    fields = set(required)
    from .native_evaluation_protocol import is_evaluation_schema, envelope
    if is_evaluation_schema(payload['output_schema']):
        envelope(payload)
        from worker.trade_evaluation_evidence import parse_evaluation_reply
        return parse_evaluation_reply(reply)
    if fields == {'symbols'}:
        parsed = parse_screening_reply(reply)
        limits = payload['output_schema'].get('properties', {}).get('symbols', {})
        minimum, maximum = limits.get('minItems', 1), limits.get('maxItems', 2)
        if (type(minimum) is not int or type(maximum) is not int
                or not 1 <= minimum <= maximum <= 2):
            raise ReplyIncomplete('NEUROBRO_SCHEMA_UNVERIFIED')
        if not minimum <= len(parsed['symbols']) <= maximum:
            raise ReplyIncomplete('NEUROBRO_SCREENING_COUNT_MISMATCH')
        context = payload.get('context') or {}
        if type(context) is not dict:
            raise ReplyIncomplete('NEUROBRO_SCHEMA_UNVERIFIED')
        if 'requested_count' in context and (type(context['requested_count']) is not int
                or context['requested_count'] != len(parsed['symbols'])):
            raise ReplyIncomplete('NEUROBRO_SCREENING_COUNT_MISMATCH')
        excluded = context.get('excluded_symbols', [])
        if type(excluded) is not list or any(type(item) is not str for item in excluded):
            raise ReplyIncomplete('NEUROBRO_SCHEMA_UNVERIFIED')
        if set(parsed['symbols']).intersection(excluded):
            raise ReplyIncomplete('NEUROBRO_SCREENING_EXCLUDED_SYMBOL')
    elif fields == {'symbol', 'order_ref', 'decision'}:
        context = payload.get('context') or {}
        pending = context.get('pending_review') or {}
        reference = pending.get('intent_ref')
        requested = pending.get('symbol')
        if (type(reference) is not str or re.fullmatch(r'[a-f0-9]{64}', reference) is None
                or context.get('symbol') != requested
                or re.fullmatch(r'pending-review-v1:' + reference[:32] + r':[1-9][0-9]*',
                    payload.get('operation', '')) is None):
            raise ReplyIncomplete('NEUROBRO_ORDER_UNVERIFIED')
        parsed = {'symbol': requested, 'order_ref': reference,
            'decision': parse_pending_reply(reply, requested)}
    else:
        allowed = {'symbol', 'side', 'entry_price', 'limit_entry', 'stop_loss', 'take_profit', 'risk_reward'}
        if not {'symbol', 'side', 'stop_loss', 'take_profit', 'risk_reward'} <= fields <= allowed:
            raise ReplyIncomplete('NEUROBRO_SCHEMA_UNVERIFIED')
        parsed = parse_analysis_reply(reply, (payload.get('context') or {}).get('symbol'),
            readable_hold_caveats=_is_top50_analysis(payload), entry_sl=entry_sl_analysis(payload))
    output = {key: parsed[key] for key in required}
    # The real native HTTP encoder emits JSON numbers, and the worker restores
    # decimal values from their JSON lexemes. Never let a float silently shift
    # Neurobro's ENTRY/SL/TP to a nearby representable price.
    for key in ('entry_price', 'limit_entry', 'stop_loss', 'take_profit', 'risk_reward'):
        value = output.get(key)
        if value is None:
            continue
        number = Decimal(str(value))
        if number == number.to_integral_value():
            output[key] = int(number)
        else:
            candidate = float(number)
            if not math.isfinite(candidate) or Decimal(json.dumps(candidate, allow_nan=False)) != number:
                raise ReplyIncomplete('NEUROBRO_LEVEL_PRECISION_UNSUPPORTED')
            output[key] = candidate
    return output


def screening_public_exclusions_valid(context):
    if 'public_excluded_symbols' not in context:
        return True
    public = context['public_excluded_symbols']
    return (type(public) is list
        and all(type(symbol) is str and re.fullmatch(r'[A-Z0-9]{2,18}USDT', symbol) for symbol in public)
        and public == sorted(set(public))
        and set(public) <= set(context['excluded_symbols']))


def _screening_neutral_followup(count):
    capacity = {1: 'satu coin', 2: 'dua coin'}.get(count, 'kapasitas yang diminta')
    return ('Mohon nyatakan pilihan final untuk ' + capacity
        + ' dalam bentuk COIN: simbol USDT Perpetual.')


_SCREENING_REPEAT_DIRECTIVE = re.compile(
    r"\b(?:jangan|dilarang|do not|don['’]t|never)\s+"
    r'(?:ulang(?:i)?|mengulang(?:i)?|repeat|reselect|'
    r'(?:pilih|memilih|analisis|menganalisis|bahas|membahas|sertakan)\s+(?:ulang|kembali|lagi))\b'
    r'|\b(?:hindari|kecualikan|lewati|abaikan|avoid|exclude|skip|omit|'
    r'jangan\s+(?:pilih|memilih|sertakan|gunakan))\b[^.?!;\n]{0,120}\b'
    r'(?:(?:sudah|telah|pernah)\s+(?:dibahas|dianalisis|dipilih|disebut|direkomendasikan)|'
    r'(?:coin|koin|simbol|token|pilihan|daftar)\s+(?:lama|sebelumnya|tadi)|'
    r'(?:previously|already)\s+(?:discussed|analy[sz]ed|picked|chosen|selected)|[A-Z0-9]{2,18}USDT)\b',
    re.IGNORECASE)


def screening_clarification_question(payload, question, *, live=False):
    """Keep a live Mini clarification from publishing an unverified coin exclusion."""
    context = payload.get('context') or {}
    if (live or 'public_excluded_symbols' in context) and _SCREENING_REPEAT_DIRECTIVE.search(question):
        limits = payload.get('output_schema', {}).get('properties', {}).get('symbols', {})
        return _screening_neutral_followup(context.get('requested_count', limits.get('minItems')))
    return question


def screening_excluded_followup(payload, symbols, count, *, live=False):
    """Describe public exposure only and retain the exact legacy posting grammar."""
    context = payload.get('context') or {}
    capacity = 'satu coin' if count == 1 else 'dua coin'
    if 'public_excluded_symbols' in context:
        if not screening_public_exclusions_valid(context):
            raise ReplyIncomplete('NEUROBRO_SCHEMA_UNVERIFIED')
        public = [symbol for symbol in symbols if symbol in context['public_excluded_symbols']]
        if not public:
            return _screening_neutral_followup(count)
        explanation = 'Koin ' + ', '.join(public) + ' memiliki posisi atau limit entry aktif. '
    elif live:
        return _screening_neutral_followup(count)
    else:
        invalid = [symbol for symbol in symbols if symbol in context.get('excluded_symbols', [])]
        explanation = 'Koin ' + ', '.join(invalid) + ' sudah dikecualikan dari siklus ini. '
    return (explanation + 'Pilih pengganti, pertahankan kandidat yang masih sah, lalu nyatakan pilihan final '
        'untuk ' + capacity + '. Jangan berikan level setup sebelum chart coin tersebut dikirim.')


def screening_json_contract(count, *, public_scope):
    # Do not seed a real coin recommendation in the example.
    symbols = ['SIMBOL_USDT', 'SIMBOLLAIN_USDT'][:count or 1]
    instruction = (f'Isi SYMBOLS dengan tepat {count} coin' if count is not None
        else 'Isi SYMBOLS sesuai jumlah coin yang diminta')
    selection_rule = (' dari pilihan final. Cantumkan tiap simbol satu kali dan jangan sertakan coin pembanding. '
        if public_scope else ', tanpa duplikasi, coin pembanding, atau coin yang dikecualikan. ')
    return (instruction + selection_rule
        + 'Ganti contoh dengan simbol Binance yang sebenarnya, tanpa pemisah atau nomor urut tambahan. '
        + 'Format: ' + json.dumps({'SYMBOLS': symbols}, separators=(',', ':')) + '.')
