"""Exercise the real nested Market -> HTTPS allowlist, without network."""
import io
import json
import unittest
from unittest.mock import patch

from worker.core import Review
from worker.http_client import request
from worker.market import Market


TICKER = "https://fapi.binance.com/fapi/v1/ticker/24hr"


class FakeResponse(io.BytesIO):
    code = 200
    headers = {}


class Top50TickerTransport(unittest.TestCase):
    def test_market_loads_official_all_symbol_tickers_through_real_transport(self):
        payload = [{"symbol": "BTCUSDT", "quoteVolume": "123456.78"}]
        with patch("worker.http_client.build_opener") as opener:
            opener.return_value.open.return_value = FakeResponse(json.dumps(payload).encode())
            self.assertEqual(Market().get("ticker/24hr"), payload)
            sent = opener.return_value.open.call_args.args[0]
            self.assertEqual(sent.full_url, TICKER)
            self.assertEqual(sent.get_method(), "GET")
            self.assertIsNone(sent.data)
            self.assertIsNone(sent.get_header("Authorization"))

    def test_ticker_does_not_allow_query_fragment_body_or_mutations(self):
        with patch("worker.http_client.build_opener") as opener:
            for method, url, body in (
                ("GET", TICKER + "?symbol=BTCUSDT", None),
                ("GET", TICKER + "?", None),
                ("GET", TICKER + "#fragment", None),
                ("GET", TICKER, {}),
                ("POST", TICKER, None),
                ("GET", TICKER.replace("https://", "http://"), None),
                ("GET", TICKER.replace(".com/", ".com:443/"), None),
                ("GET", "https://fapi.binance.com/fapi/v1/order", None),
            ):
                with self.subTest(method=method, url=url, body=body):
                    with self.assertRaisesRegex(Review, "BINANCE_ENDPOINT_DENIED"):
                        request(method, url, body=body)
            opener.assert_not_called()

    def test_market_guard_still_rejects_per_symbol_ticker_requests(self):
        with patch("worker.http_client.build_opener") as opener:
            with self.assertRaisesRegex(Review, "MARKET_ENDPOINT_DENIED"):
                Market().get("ticker/24hr", "symbol=BTCUSDT")
            opener.assert_not_called()

    def test_ticker_transport_does_not_treat_rate_limit_as_data(self):
        response = FakeResponse()
        response.code = 429
        response.headers = {"Retry-After": "3"}
        with patch("worker.http_client.build_opener") as opener:
            opener.return_value.open.return_value = response
            self.assertEqual(request("GET", TICKER), (429, {"retry-after": "3"}, None))
