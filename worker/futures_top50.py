"""Public-volume ranking and immutable snapshot validation."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from zoneinfo import ZoneInfo

WIB = ZoneInfo("Asia/Jakarta")
SOURCE = "binance-usds-m:/fapi/v1/exchangeInfo+/fapi/v1/ticker/24hr:quoteVolume"
SYMBOL = re.compile(r"[A-Z0-9]+USDT\Z")
WIDTH = 50


def trading_day(now):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Expected timezone-aware time")
    return now.astimezone(WIB).date().isoformat()


def choose_ranked(exchange_info, ticker_rows):
    """Require coverage of the currently trading USDT perpetual universe."""
    universe = {
        row["symbol"] for row in exchange_info["symbols"]
        if (row.get("status"), row.get("contractType"), row.get("quoteAsset"))
        == ("TRADING", "PERPETUAL", "USDT") and SYMBOL.fullmatch(row.get("symbol", ""))
    }
    volumes = {}
    if not isinstance(ticker_rows, list):
        raise ValueError("Expected Binance all-symbol ticker array")
    for row in ticker_rows:
        symbol = row.get("symbol")
        if symbol not in universe:
            continue
        if symbol in volumes:
            raise ValueError("Duplicate ticker: " + symbol)
        try:
            v = Decimal(str(row["quoteVolume"]))
        except (InvalidOperation, KeyError) as exc:
            raise ValueError("Invalid quote volume: " + symbol) from exc
        if not v.is_finite() or v < 0:
            raise ValueError("Invalid quote volume: " + symbol)
        volumes[symbol] = (v, str(row["quoteVolume"]))
    if volumes.keys() != universe or len(universe) < WIDTH:
        raise ValueError("Incomplete USDT perpetual ticker coverage")
    order = sorted(volumes)
    order.sort(key=lambda s: volumes[s][0], reverse=True)
    return [[s, volumes[s][1]] for s in order[:WIDTH]]


def freeze_snapshot(captured, exchange_info, tickers, *, checked_at):
    day = trading_day(captured)
    if day != trading_day(checked_at) or captured > checked_at:
        raise ValueError("Snapshot crossed the WIB boundary")
    ranking = choose_ranked(exchange_info, tickers)
    payload = json.dumps(ranking, separators=(",", ":"))
    ranked_symbols = {symbol for symbol, _ in ranking}
    windows = {}
    captured_ms = int(captured.timestamp() * 1000)
    for row in tickers:
        symbol = row.get("symbol")
        if symbol not in ranked_symbols:
            continue
        start, end = row.get("openTime"), row.get("closeTime")
        if (type(start) is not int or type(end) is not int
                or not 0 < start <= end <= captured_ms):
            raise ValueError("Invalid Binance ticker window: " + symbol)
        windows[symbol] = [start, end]
    window_json = json.dumps(windows, sort_keys=True, separators=(",", ":"))
    instant = captured.astimezone(timezone.utc).isoformat()
    sha = snapshot_hash(day, instant, SOURCE, payload, window_json)
    return dict(day=day, captured_utc=instant, source=SOURCE, ranking=ranking,
                ticker_windows_ms=windows, sha=sha)


def snapshot_hash(day, captured, source, payload, windows):
    return hashlib.sha256(json.dumps([day, captured, source, payload, windows],
                          separators=(",", ":")).encode()).hexdigest()


def verify_snapshot(value, day):
    if (not isinstance(value, dict) or value.get("day") != day or value.get("source") != SOURCE
            or len(value["ranking"]) != WIDTH):
        raise ValueError("Ranking identity mismatch")
    if trading_day(datetime.fromisoformat(value["captured_utc"])) != day:
        raise ValueError("Ranking date mismatch")
    payload = json.dumps(value["ranking"], separators=(",", ":"))
    windows = json.dumps(value["ticker_windows_ms"], sort_keys=True, separators=(",", ":"))
    if snapshot_hash(day, value["captured_utc"], SOURCE, payload, windows) != value["sha"]:
        raise ValueError("Ranking provenance mismatch")
    return value
