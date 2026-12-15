"""Exercise the pinned, original image_artifacts function offline."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from agent import native_pending_protocol as protocol
from agent.native_screening_recovery import NATIVE_DOM_SHA256


class NotSubmitted(Exception):
    pass


class NativeChartWitnessTests(unittest.TestCase):
    def setUp(self):
        fixture = Path(__file__).parent / 'fixtures/native_evaluation_upload_abi.json'
        original = json.loads(fixture.read_text())['functions']['image_artifacts']
        self.assertEqual(original['sha256'], protocol._ARTIFACTS_SHA256)
        self.assertEqual(protocol._DOM_SHA256, NATIVE_DOM_SHA256)
        # Imports in the real module change the compiler's global name resolution.
        header = 'import hashlib, os, re\nfrom pathlib import Path\n'
        self.source = (header + '\n' * (original['line'] - 1 - header.count('\n')) +
                       original['source']).encode()
        self.native = dict(__name__='browser_runtime.dom', __file__=protocol._DOM_PATH,
            request_kind=lambda value, files: 'ANALYSIS', NotSubmitted=NotSubmitted,
            datetime=datetime, timezone=timezone, os=os, re=re, Path=Path, hashlib=hashlib,
            png_valid=lambda raw: raw.startswith(b'\x89PNG'))
        exec(compile(self.source, protocol._DOM_PATH, 'exec', dont_inherit=True), self.native)
        self.validator = self.native['image_artifacts']
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths, self.charts = [], []
        for frame in ('15m', '1h'):
            path = Path(folder.name) / (frame + '.png')
            raw = b'\x89PNG' + frame.encode() * 600
            path.write_bytes(raw)
            self.paths.append(path)
            self.charts.append(dict(source='BINANCE_USDM_FUTURES_WEBSITE_SCREENSHOT',
                captured_at=datetime.now(timezone.utc).isoformat(), timeframe=frame,
                symbol='OUSDT', bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest()))

    def install_fixture(self, source):
        # Use the retained function in place of the private full runtime file.
        trial = source.replace(b'{2,24}', b'{1,24}')
        with patch.object(Path, 'read_bytes', return_value=source), patch.multiple(protocol,
                _DOM_SHA256=hashlib.sha256(source).hexdigest(),
                _DOM_TRIAL_SHA256=hashlib.sha256(trial).hexdigest()):
            protocol.install_dom_protocol(self.native)
        self.validator = self.native['image_artifacts']

    def test_only_single_base_constant_changes_and_reinstall_is_idempotent(self):
        prior = self.validator
        before = prior.__code__
        btc = [dict(chart, symbol='BTCUSDT') for chart in self.charts]
        old_results = self.validator(self.paths, btc)
        with self.assertRaises(NotSubmitted):
            self.validator(self.paths, self.charts)
        self.install_fixture(self.source)
        installed = self.validator
        after = installed.__code__
        self.assertIsNot(prior, installed)
        self.assertIs(prior.__code__, before)
        with self.assertRaises(NotSubmitted):
            prior(self.paths, self.charts)
        self.assertTrue(self.validator.__harun_single_base_witness__)
        self.assertEqual(after.co_code, before.co_code)
        self.assertEqual([(a, b) for a, b in zip(before.co_consts, after.co_consts) if a != b],
            [('[A-Z0-9]{2,24}USDT', '[A-Z0-9]{1,24}USDT')])
        self.assertEqual(old_results, self.validator(self.paths, btc))
        self.assertEqual([item[2] for item in self.validator(self.paths, self.charts)], self.charts)
        self.assertEqual(self.validator([], []), [])
        self.install_fixture(self.source)
        self.assertIs(self.validator, installed)
        self.assertIs(self.validator.__code__, after)
        self.assertEqual(self.native['request_kind']({}, []), 'ANALYSIS')

    def test_invalid_witness_or_wrong_coin_is_still_refused(self):
        self.install_fixture(self.source)
        for symbol in ('USDT', '_USDT', 'oUSDT', 'O/USDT', 'A'*25+'USDT', 'OUSDT\n'):
            with self.subTest(symbol=symbol), self.assertRaises(NotSubmitted):
                self.validator(self.paths, [dict(row, symbol=symbol) for row in self.charts])
        for change in (dict(symbol='BTCUSDT'), dict(timeframe='15m'), dict(source='FAKE'),
                       dict(sha256='0'*64), dict(bytes=900), dict(captured_at='2020-01-01T00:00:00Z')):
            with self.subTest(change=change), self.assertRaises(NotSubmitted):
                self.validator(self.paths, [self.charts[0], dict(self.charts[1], **change)])
        with self.assertRaises(NotSubmitted):
            self.validator(self.paths, self.charts, max_age=301)
        self.paths[0].write_bytes(b'X'*2000)
        invalid = dict(self.charts[0], sha256=hashlib.sha256(b'X'*2000).hexdigest(), bytes=2000)
        with self.assertRaises(NotSubmitted):
            self.validator(self.paths, [invalid, self.charts[1]])

    def test_different_source_changed_body_and_stale_code_fail_before_install(self):
        original = self.validator.__code__
        with patch.object(Path, 'read_bytes', return_value=self.source), self.assertRaises(ValueError):
            protocol.install_dom_protocol(self.native)
        for change in (self.source.replace(b'8000000', b'9000000'),
                       self.source.replace(b'{2,24}', b'{0,24}'), self.source + b'\n' + self.source):
            with self.assertRaises(ValueError):
                self.install_fixture(change)
        self.assertIs(self.validator.__code__, original)
        self.validator.__code__ = original.replace(co_consts=original.co_consts + ('unexpected',))
        with self.assertRaises(ValueError):
            self.install_fixture(self.source)
        self.assertFalse(hasattr(self.validator, '__harun_single_base_witness__'))
