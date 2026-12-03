"""An expired, fully excluded author choice has no execution authority."""
from datetime import datetime, timezone
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import test_generic_screening_response_recovery as generic
from worker import screening_response_recovery as recovery
from worker.account_state import screening_contract
from worker.core import Review


class ExcludedScreeningRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.case = generic.GenericScreeningResponseRecoveryTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.db.execute(recovery.RECEIVED_SCHEMA)
        self.operation = generic.OP
        self.old_age = generic.NOW - 1800
        self.case.db.execute('UPDATE api_requests SET created=? WHERE operation=?',
            (self.old_age, self.operation))
        self.envelope = self.evidence()

    def evidence(self, reply='COIN: AVAXUSDT\n\n{"SYMBOLS":["AVAXUSDT"]}', **options):
        c = self.case
        envelope = c.fixture(approval=False, operation=self.operation, reply=reply, **options)
        proof = envelope['observation']
        proof.update(room_initial_state='BOUND')
        proof['room_witness']['journal_url_matches'] = True
        # The native return stopped on a locator timeout at the initial turn,
        # without claiming NOT_SENT or an accepted/followup response.
        proof['screening_ended_return'] = {'value': {
            'operation': self.operation, 'request_sha256': c.request_hash,
            'phase': 'INITIAL', 'accepted_reply_sha256': None, 'followup_intent_sha256': [],
            'chain': [{'class': 'OutcomeUnknown'}, {'class': 'TimeoutError'}, {'class': 'TimeoutError'}]}}
        key = recovery._digest({'operation': self.operation, 'request_sha256': c.request_hash})[:16]
        envelope['capture_name'] = f"received-analysis-observation-{key}-{envelope['capture_sha256']}.json"
        return c.seal(envelope)

    def request(self, count, round, *, insert=False):
        c = self.case
        previous = self.operation
        self.operation = f'{generic.CYCLE}:screening:{round}:{count}'
        context = {**c.context, 'requested_count': count}
        c.body, serialized, c.request_hash = c.source.request_body(self.operation, c.body['prompt'],
            screening_contract(count)[1], context)
        c.payload = {**c.body, 'request_sha256': c.request_hash}
        if insert:
            c.db.execute("INSERT INTO robot_jobs VALUES (?,?,'SCREENING',NULL,'NEEDS_REVIEW',NULL)",
                (self.operation, generic.CYCLE))
            c.db.execute("INSERT INTO api_requests VALUES (?,NULL,?,'NEEDS_REVIEW',?,1,NULL,'NEUROBRO_BROWSER_OUTCOME_UNKNOWN')",
                (self.operation, c.request_hash, self.old_age))
            c.db.execute('INSERT INTO research_browser_requests VALUES (?,?,?,?,?,?)',
                (self.operation, c.source.BROWSER_PROVIDER, c.source.BROWSER_CONTRACT, c.request_hash,
                    c.body['marker'], serialized))
        else:
            c.db.execute('UPDATE robot_jobs SET operation=? WHERE operation=?', (self.operation, previous))
            c.db.execute('UPDATE api_requests SET operation=?,body_hash=? WHERE operation=?',
                (self.operation, c.request_hash, previous))
            c.db.execute('UPDATE research_browser_requests SET operation=?,request_sha256=?,marker=?,request_body=? '
                'WHERE operation=?', (self.operation, c.request_hash, c.body['marker'], serialized, previous))

    def recover(self, envelope=None, *, now=generic.NOW, catalog=None, permitted=lambda: True):
        c = self.case
        return recovery.recover_received_screening(c.provider, envelope or self.envelope,
            catalog=c.forbid if catalog is None else catalog, max_age=180, now=now, permitted=permitted)

    def row(self, table):
        return self.case.row(table, self.operation)

    def assert_never_retires(self, envelope=None, *, permit=True):
        snapshot = tuple(self.case.db.iterdump())
        with self.assertRaises(Review):
            self.recover(envelope, catalog=self.case.catalog, permitted=lambda: permit)
        self.assertEqual(tuple(self.case.db.iterdump()), snapshot)

    def test_native_bound_final_avax_is_retired_with_proof_no_mini_catalog_or_receipt(self):
        c = self.case
        finances = c.finances()
        api = self.row('api_requests')
        request = self.row('research_browser_requests')
        self.assertEqual(self.recover(), 'NOEXEC')
        journal = self.row('screening_response_recoveries')
        proof = json.loads(journal['proof'])
        self.assertEqual(proof['retirement']['kind'], recovery.EXCLUDED_NOEXEC)
        self.assertEqual(proof['retirement']['selected_symbols'], ['AVAXUSDT'])
        self.assertFalse(proof['retirement']['canonical_result'])
        self.assertEqual(proof['retirement']['retry_not_before'], generic.NOW + 60)
        self.assertEqual(proof['observation'], self.envelope['observation'])
        self.assertEqual(json.loads(journal['preimage'])['api_requests'], api)
        self.assertEqual(self.row('api_requests'), {**api, 'state': 'RECEIVED_INELIGIBLE_NOT_EXECUTED',
            'failure_code': 'INVALID_SCREENING_SYMBOL'})
        self.assertEqual(self.row('research_browser_requests'), request)
        self.assertIsNone(self.row('research_browser_responses'))
        self.assertEqual(self.row('robot_jobs')['state'], 'REQUEST_REJECTED')
        self.assertEqual(c.finances(), finances)
        data = json.loads(self.row('robot_cycles')['data'])
        self.assertEqual(data, {**c.data, 'screen': 9, 'replacements': 9, 'round_symbols': [], 'replacement_due': 1})
        for offset, due in ((59, 0), (60, 1), (86400, 0)):
            with patch.object(recovery.time, 'time', return_value=generic.NOW + offset):
                self.assertEqual(recovery.received_screening_replacement_due(c.db, generic.CYCLE, data), due)

    def test_coordinator_waits_after_read_only_retirement_and_then_releases(self):
        c = self.case
        c.provider.observe_received_screening = lambda op: self.envelope
        c.provider.review_received_screening = c.forbid
        coordinator = SimpleNamespace(db=c.db, neuro=c.provider,
            market=SimpleNamespace(catalog=c.forbid, max_age=180),
            allowed=lambda today: today == generic.DAY,
            store=SimpleNamespace(report=lambda state, account, **details: (state, details['wait_reason'])))
        with patch.object(recovery.time, 'time', return_value=generic.NOW):
            self.assertEqual(recovery.resume_uncertain_screening(coordinator, generic.DAY, {}),
                ('WAITING', recovery.EXCLUDED_RETRY))
        with patch.object(recovery.time, 'time', return_value=generic.NOW + 59):
            self.assertEqual(recovery.resume_uncertain_screening(coordinator, generic.DAY, {}),
                ('WAITING', recovery.EXCLUDED_RETRY))
        with patch.object(recovery.time, 'time', return_value=generic.NOW + 60):
            self.assertIsNone(recovery.resume_uncertain_screening(coordinator, generic.DAY, {}))

    def test_both_requested_pairs_must_be_excluded_and_repeated_failure_backs_off(self):
        c = self.case
        self.assertEqual(self.recover(), 'NOEXEC')
        self.request(2, 10, insert=True)
        c.db.execute("UPDATE robot_cycles SET state='NEEDS_REVIEW' WHERE id=?", (generic.CYCLE,))
        mixed = self.evidence('{"SYMBOLS":["AVAXUSDT","SUIUSDT"]}')
        self.assert_never_retires(mixed)
        both = self.evidence('{"SYMBOLS":["AVAXUSDT","INJUSDT"]}')
        self.assertEqual(self.recover(both, now=generic.NOW + 10), 'NOEXEC')
        seal = json.loads(self.row('screening_response_recoveries')['proof'])['retirement']
        self.assertEqual(seal['selected_symbols'], ['AVAXUSDT', 'INJUSDT'])
        self.assertEqual(seal['retry_not_before'], generic.NOW + 130)

    def test_fresh_or_ambiguous_or_technical_or_prose_only_have_no_exclusion_seal(self):
        c = self.case
        for reply in ('COIN: AVAXUSDT',
            'COIN PILIHAN:\nSUIUSDT\n\n{"SYMBOLS":["AVAXUSDT"]}',
            'Jika volume naik:\n\n{"SYMBOLS":["AVAXUSDT"]}',
            'CSV tidak terbaca.\n\n{"SYMBOLS":["AVAXUSDT"]}',
            '{"SYMBOLS":["AVAXUSDT","AVAXUSDT"]}'):
            with self.subTest(reply=reply):
                self.assert_never_retires(self.evidence(reply))
        c.db.execute('UPDATE api_requests SET created=? WHERE operation=?', (generic.NOW - 90, self.operation))
        self.assert_never_retires()

    def test_mismatched_room_prompt_or_nonterminal_observation_are_refused(self):
        c = self.case
        for change in (
            lambda p: p['room_witness'].update(journal_url_matches=False),
            lambda p: p['rows'][0].update(text='different prompt'),
            lambda p: p['rows'][1].update(complete=False),
            lambda p: p['operation_scope'].update(unmatched_intents=['later-send']),
            lambda p: p['screening_ended_return']['value'].update(followup_intent_sha256=['a' * 64]),
            lambda p: p.update(stable_snapshot_reads=3),
        ):
            with self.subTest(change=change):
                changed = self.evidence()
                change(changed['observation'])
                self.assert_never_retires(c.seal(changed))
        self.assert_never_retires(self.evidence(followup=True))

    def test_owner_stop_or_descendant_prevents_retirement(self):
        c = self.case
        self.assert_never_retires(permit=False)
        with self.assertRaisesRegex(Review, 'RESEARCH_PAUSED'):
            calls = iter([True, False])
            self.recover(permitted=lambda: next(calls))
        self.assertIsNone(self.row('screening_response_recoveries'))
        c.db.execute('INSERT INTO order_intents VALUES (?,?,?,?,?)',
            ('descendant', self.operation, 'AVAXUSDT', 'NEEDS_REVIEW', 'existing order state'))
        self.assert_never_retires()
        c.db.execute("DELETE FROM order_intents WHERE id='descendant'")
        c.db.execute("INSERT INTO robot_jobs VALUES (?,?,'ANALYSIS','AVAXUSDT','PENDING',NULL)",
            (generic.CYCLE + ':analysis-v9:later', generic.CYCLE))
        self.assert_never_retires()

    def test_restarts_are_idempotent_and_old_late_reply_cannot_open_a_receipt(self):
        c = self.case
        self.assertEqual(self.recover(), 'NOEXEC')
        restarted = sqlite3.connect(':memory:', isolation_level=None)
        restarted.row_factory = sqlite3.Row
        self.addCleanup(restarted.close)
        c.db.backup(restarted)
        c.provider.db = restarted
        snapshot = tuple(restarted.iterdump())
        self.assertEqual(self.recover(now=generic.NOW + 86400), 'NOEXEC')
        result = dict(operation=self.operation, marker=c.body['marker'], request_sha256=c.request_hash,
            output={'symbols': ['AVAXUSDT']}, assistant_text=self.envelope['observation']['rows'][-1]['text'],
            response_id='native-late-reply', chart_evidence=[])
        with self.assertRaises(Review):
            c.provider._record_browser_response(self.operation, c.body, c.request_hash, result,
                c.body['output_schema'], c.forbid, c.context, catalog=c.catalog, recovery=True)
        self.assertEqual(tuple(restarted.iterdump()), snapshot)

    def test_rollover_retires_old_cycle_without_requesting_replacement_on_old_day(self):
        midnight = datetime(2026, 11, 5, 17, tzinfo=timezone.utc).timestamp()
        now = midnight + 10
        envelope = self.evidence()
        envelope['observation'].update(observed_at=now - 2, finished_at=now - 1)
        self.assertEqual(self.recover(self.case.seal(envelope), now=now), 'NOEXEC')
        old = self.row('robot_cycles')
        self.assertEqual(old['state'], 'COMPLETE')
        self.assertNotIn('replacement_due', json.loads(old['data']))
        coordinator = SimpleNamespace(db=self.case.db, allowed=self.case.forbid)
        with patch.object(recovery.time, 'time', return_value=now):
            self.assertIsNone(recovery._resume_unknown_cooldown(coordinator, '2026-11-06', {}))


if __name__ == '__main__':
    unittest.main()
