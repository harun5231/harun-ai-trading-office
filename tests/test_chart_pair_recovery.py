"""Two PNG analysis proofs, legacy custody and conditional entry regression."""
import copy
import json
import unittest
from unittest.mock import patch

from agent.native_analysis_material import CHART_KIND, validate_prepared
from agent.native_data_files import FINAL_JSON_REQUEST_ENDING
from agent.neurobro_reply import ReplyIncomplete, parse_reply_for_payload
from tests import test_analysis_response_recovery as recovery
from tests import test_top50_entry_sl_browser as browser
from worker.analysis_response_recovery import _material, digest, wire
from worker.core import Review
from worker.neuroapi import SETUP_SCHEMA_V4
from worker.top50_screening import prompt


class ChartPairRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.case = recovery.AnalysisResponseRecoveryTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def turn(self, legacy_initial=False):
        proof = copy.deepcopy(self.case.envelope['observation'])
        record = proof['receipt_files']['native.intent.json']
        for i, prefix in enumerate(('initial', 'followup')):
            if i == 0 and legacy_initial:
                continue
            key = prefix + '_attachment_names'
            record['value'][key] = record['value'][key][:2]
            group, = proof['file_tiles'][i]['file_tile_witnesses']
            group.update(names=group['names'][:2], witness=group['witness'][:2])
        record.update(sha256=digest(record['value']), bytes=len(wire(record['value'], ascii=True).encode()))
        return proof

    def check(self, proof):
        return _material(proof, self.case.payload, self.case.provider, self.case.created)

    def test_existing_and_new_followups_keep_their_own_bound_tiles(self):
        for legacy in (True, False):
            charts, _, stale = self.check(self.turn(legacy))
            self.assertFalse(stale)
            self.assertEqual([chart['timeframe'] for chart in charts], ['15m', '1h'])

    def test_neither_a_preview_nor_incomplete_or_foreign_witnesses_can_replace_delivery(self):
        for mutation in ('no_tiles', 'one', 'extra', 'duplicate', 'invisible', 'wrong_image',
                         'unreadable', 'wrong_prompt', 'wrong_symbol'):
            with self.subTest(mutation=mutation), self.assertRaises(Review):
                proof = self.turn()
                tile = proof['file_tiles'][1]
                witnesses = tile['file_tile_witnesses'][0]['witness']
                if mutation == 'no_tiles': proof['file_tiles'] = []
                if mutation == 'one': witnesses.pop()
                if mutation == 'extra': witnesses.append(dict(name='extra.csv'))
                if mutation == 'duplicate': witnesses[0]['matches'] = 2
                if mutation == 'invisible': tile['images'][0]['visible'] = False
                if mutation == 'wrong_image': tile['images'][0]['alt'] = tile['images'][1]['alt']
                if mutation == 'unreadable': tile['images'][1]['decoded']['width'] = 0
                if mutation == 'wrong_prompt': tile['prompt_sha256'] = '0' * 64
                if mutation == 'wrong_symbol':
                    entry = proof['receipt_files']['native.intent.json']
                    entry['value']['followup_chart_evidence'][0]['symbol'] = 'FAKEUSDT'
                    entry.update(sha256=digest(entry['value']), bytes=len(wire(entry['value'], ascii=True).encode()))
                self.check(proof)

    def test_no_partial_or_downgraded_csv_receipt(self):
        original = self.case.missing_prompt()['observation']['prepared_materials'][0]['value']
        validate_prepared(original, self.case.payload)
        pair = dict(original, schema_version=2, kind=CHART_KIND,
                    csv_receipts=[], attachment_names=original['attachment_names'][:2])
        validate_prepared(pair, self.case.payload)
        for invalid in (dict(pair, schema_version=1), dict(pair, kind=original['kind']),
                        dict(pair, csv_receipts=original['csv_receipts']),
                        dict(pair, attachment_names=pair['attachment_names'][::-1]),
                        dict(original, attachment_names=pair['attachment_names'])):
            with self.assertRaises(ValueError):
                validate_prepared(invalid, self.case.payload)


class EntryConditionTests(unittest.TestCase):
    def test_entry_trigger_outside_json_is_significant_with_or_without_line_breaks(self):
        payload = dict(operation='2026-12-15:robot-v9:1:analysis-v9:EVAAUSDT',
                       prompt=prompt('EVAAUSDT'), output_schema=SETUP_SCHEMA_V4,
                       context={'symbol': 'EVAAUSDT'})
        final = '{"COIN":"EVAAUSDT","ARAH":"SHORT","ENTRY":"0.5030","SL":"0.5210"}'
        for gap in (' ', '\n\n'):
            for price in ('$0,5030', '0.5030'):
                text = ('Entry perlu menunggu retrace.' + gap + '**ENTRY:** ' + price +
                        ' selepas harga naik semula ke kawasan $0,5010-$0,5040 dan gagal reclaim. '
                        'SL: $0,5210 di atas swing. TP: $0,4670.\n' + final)
                with self.assertRaisesRegex(ReplyIncomplete, 'NEUROBRO_SETUP_CONDITIONAL'):
                    parse_reply_for_payload(text, payload)
        active = parse_reply_for_payload('Konfirmasi sudah terpenuhi.\n' + final, payload)
        self.assertEqual((active['side'], active['limit_entry'], active['stop_loss']), ('SHORT', .503, .521))
        hold = '{"COIN":"EVAAUSDT","ARAH":"HOLD","ENTRY":null,"SL":null}'
        self.assertEqual(parse_reply_for_payload('Tunggu retrace.\n' + hold, payload)['side'], 'HOLD')

    def test_complete_draft_does_not_override_the_authors_trigger(self):
        case = browser.EntrySLBrowserTests()
        self.addCleanup(case.doCleanups)
        with patch.object(browser, 'prompt', prompt):
            case.setUp()
            reply = json.dumps(case.answer)
            result = case.ask('ENTRY: $65000.25 setelah ada konfirmasi rejection.\n' + reply,
                              'Konfirmasi rejection sudah terpenuhi.\n' + reply, '')
        self.assertEqual(result.bridge.clicks, 2)
        followup = result.bridge.messages[2]['text']
        self.assertIn('syarat konfirmasi ENTRY terkait rejection', followup)
        self.assertTrue(followup.startswith('Bagaimana '))
        self.assertNotRegex(followup, r'(?i)\b(?:apakah|atau|LONG|SHORT|HOLD)\b')
        self.assertNotIn('CSV', followup)
        self.assertTrue(followup.endswith(FINAL_JSON_REQUEST_ENDING))
