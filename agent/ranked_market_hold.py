"""Recognize a resolved LIMIT alternative within one authenticated analysis.

The native parser and the original Mini review are still required by callers.
This check can only suppress another question about the same no-entry decision.
"""
import re

from .neurobro_reply import (
    ReplyIncomplete, _analysis_hold_summary, _public_json_tail, analysis_input_unreadable,
    attributed_symbols, clean, parse_analysis_reply,
)

_LIMIT = re.compile(r'\b(?:limit\s+entr[yi]|entr[yi]\s+limit|order\s+limit)\b', re.I)
_REJECT = re.compile(
    r'\b(?:tidak|belum|tak)\s+ada\s+(?:level\s+)?(?:limit\s+entr[yi]|entr[yi]\s+limit|order\s+limit)'
    r'(?:\s+(?:15m|15\s+menit|alternatif|lain|yang|saat\s+ini)){0,4}\s+(?:valid|layak|aman)\b', re.I)
_WAIT = re.compile(
    r'\b(?:tunggu|menunggu|perlu|butuh|harus\s+ada)\b[^.!?\n]{0,80}\b'
    r'(?:retest|reclaim|penolakan|rejection|konfirmasi|candle|breakout|struktur|invalidasi)\b', re.I)
_ACTIVE = re.compile(
    r'\b(?:pasang|ambil|buka|eksekusi|beli|jual|buy|sell|masuk|pilih|rekomendasikan)\s+'
    r'(?:posisi\s+|order\s+|limit\s+)?(?:long|short|entry|sekarang)\b'
    r'|\b(?:entry|entri|limit|long|short)\s*(?:di|pada|[:=@-])?\s*\$?\d+(?![\d\w])'
    r'|\b(?:ada|tersedia)\s+(?:juga\s+)?(?:alternatif|setup|entry|limit)\s+(?:yang\s+)?(?:valid|layak|aktif)\b', re.I)


def answered_limit_hold(turns, symbol, question):
    """Require the posted LIMIT question, an explicit answer and a matching footer."""
    if (not isinstance(turns, (list, tuple)) or len(turns) < 4 or len(turns) % 2
            or not isinstance(symbol, str) or not isinstance(question, str)
            or not _LIMIT.search(question) or attributed_symbols(question) - {symbol}):
        return False
    user, last = turns[-2:]
    if (not isinstance(user, dict) or not isinstance(last, dict)
            or user.get('role') != 'user' or last.get('role') != 'assistant'
            or last.get('complete') is not True or not isinstance(user.get('text'), str)
            or not _LIMIT.search(user['text']) or not isinstance(last.get('text'), str)):
        return False
    text = last['text']
    try:
        tail = _public_json_tail(text, 'ANALYSIS', readable_hold_caveats=True)
        if (not tail or not _analysis_hold_summary(tail[0]) or tail[0]['COIN'].upper() != symbol
                or attributed_symbols(text) - {symbol}
                or analysis_input_unreadable(text, readable_hold_caveats=True)
                or parse_analysis_reply(text, symbol, readable_hold_caveats=True)['side'] != 'HOLD'):
            return False
        reason = clean(tail[1])
    except ReplyIncomplete:
        return False
    if (not re.match(r'^(?:keputusan(?: akhir)?\s*:\s*)?HOLD\b', reason, re.I)
            or not _REJECT.search(reason) or not _WAIT.search(reason) or _ACTIVE.search(reason)):
        return False
    # A named direction must be a future condition, never a competing present call.
    for clause in re.split(r'[;\n]|[.!?](?=\s|$)', reason):
        if re.search(r'\b(?:LONG|SHORT)\b', clause, re.I) and not re.fullmatch(
                r'\s*(?:LONG|SHORT)\s*[:—-]\s*(?:tunggu|menunggu)\b'
                r'(?:(?!\b(?:LONG|SHORT|sekarang|langsung|saat ini)\b).)*', clause, re.I):
            return False
    return True
