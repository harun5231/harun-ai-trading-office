"""An expired, fully excluded author choice has no execution authority."""
import copy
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

    def reviewed_exclusion(self, *, malformed=False, unreadable=False, partial=False):
        from agent.native_data_files import final_json_prompt
        from agent.neurobro_reply import screening_excluded_followup
        from tests.test_screening_ended_noexec import failure, review_entry

        case = self.case
        case.context.update(public_excluded_symbols=[], excluded_symbols=sorted(
            set(case.context['excluded_symbols']) | {'AAVEUSDT','FETUSDT'}))
        self.request(2, 9)
        initial = ['AAVEUSDT', 'XLMUSDT' if malformed else 'FETUSDT']
        final = ['XLMUSDT' if malformed else 'NEARUSDT', 'AAVEUSDT']
        if partial:initial=final=['AAVEUSDT','XLMUSDT']
        def answer(symbols):
            return 'Pilihan final: ' + ' dan '.join(symbols) + ' Perpetual.\n\n' + json.dumps({'SYMBOLS': symbols})
        envelope = self.evidence(answer(initial), followup=True)
        proof = envelope['observation']
        rows = proof['rows']
        rows[2]['text'] = final_json_prompt(case.payload, screening_excluded_followup(case.payload, initial, 2, live=True))
        rows[3]['text'] = answer(final)
        if malformed:
            rows[3]['text'] = rows[3]['text'][:-1] + ',}'
        reviews = ((2, initial), (4, final))
        if unreadable:
            partial = ['FAKEUSDT']
            first_reply = {**rows[1], 'text': answer(partial)}
            count_question = ('Kapasitas saat ini meminta dua coin. Pertahankan pilihan yang sudah jelas '
                'dan lengkapi jumlah coin yang belum terpenuhi, lalu nyatakan pilihan final. '
                'Belum perlu memberikan level setup sebelum chart coin tersebut dikirim.')
            first_followup = {**rows[2], 'text': final_json_prompt(case.payload,count_question)}
            rows[1]['id'] = 'native-middle'
            rows[3]['text'] = 'CSV salah. ' + answer(final)
            rows[1:1] = [first_reply,first_followup]
            proof['room_witness']['followup_user_rows'] = [2,4]
            proof['operation_scope'].update(user_rows=[0,2,4],latest_user=4,reply_row=5)
            reviews = ((2,partial),(4,initial),(6,final))
        for end, symbols in reviews:
            turns = rows[:end]
            entry = review_entry(case.payload, turns, '', self.old_age + end, symbols=symbols)
            value = entry['value']
            request = value['request']
            request['conversation_context'] = dict(native_operation=self.operation,
                native_request_sha256=case.request_hash, turns=copy.deepcopy(turns))
            response = value['response']
            response.update(needs_followup=False)
            response['decision']['action'] = 'SCREENING'
            done = value['model_operation']
            done.update(request_hash=recovery._digest(request), result=recovery._wire(response, ascii=True))
            raw = recovery._wire(value, ascii=True)
            entry.update(bytes=len(raw.encode()), sha256=recovery._sha(raw),
                name='screening-review-' + recovery._digest({key: case.payload[key] for key in
                    ('operation', 'request_sha256')}) + '-' + request['request_id'] + '.json')
            proof['review_receipts'].append(entry)
        entry = failure(case.payload, proof['page_url'], at=self.old_age + (8 if unreadable else 5),
            hook=recovery.SCREENING_FOLLOWUP_ENDED_RETURN_HOOK)
        value = entry['value']
        value.pop('gate_failure')
        reason = 'NEUROBRO_CLARIFICATION_NO_PROGRESS'
        inner = value['chain'][1]
        inner.update({'class': 'ReplyIncomplete', 'reason': reason, 'message_sha256': recovery._sha(reason),
            'message_characters': len(reason), 'frames': inner['frames'][:3]})
        raw = recovery._wire(value, ascii=True)
        entry.update(bytes=len(raw.encode()), sha256=recovery._sha(raw))
        proof['screening_ended_return'] = entry
        return case.seal(envelope)

    def test_fresh_bound_exclusions_wait_without_a_second_mini_or_catalog_call(self):
        case = self.case
        case.db.execute('UPDATE api_requests SET created=? WHERE operation=?', (generic.NOW-90, self.operation))
        case.provider.observe_received_screening = lambda operation: self.envelope
        case.provider.review_received_screening = case.forbid
        coordinator = SimpleNamespace(db=case.db, neuro=case.provider, allowed=lambda today: True,
            market=SimpleNamespace(max_age=180,catalog=case.forbid),
            store=SimpleNamespace(report=lambda state,account,wait_reason: (state,wait_reason)))
        before = tuple(case.db.iterdump())
        with patch.object(recovery.time, 'time', return_value=generic.NOW):
            result = recovery.resume_uncertain_screening(coordinator,generic.DAY,{})
        self.assertEqual(result, ('WAITING','SCREENING_EXCLUDED_RESPONSE_AWAITING_EXPIRY'))
        self.assertEqual(tuple(case.db.iterdump()), before)

    def test_reviewed_no_progress_closes_once_after_assistant_display_ids_rotate(self):
        envelope = self.reviewed_exclusion()
        for row in envelope['observation']['rows'][1::2]:
            row['id'] += '-reloaded'
        self.case.seal(envelope)
        finances = self.case.finances()
        self.assertEqual(self.recover(envelope), 'NOEXEC')
        journal = self.row('screening_response_recoveries')
        self.assertEqual(json.loads(journal['preimage'])['api_requests']['failure_code'], 'NEUROBRO_BROWSER_OUTCOME_UNKNOWN')
        retirement = json.loads(journal['proof'])['retirement']
        self.assertEqual(retirement['selected_symbols'], ['NEARUSDT', 'AAVEUSDT'])
        self.assertEqual(retirement['kind'], recovery.EXCLUDED_NOEXEC)
        self.assertEqual(self.recover(envelope, now=generic.NOW+75), 'NOEXEC')
        self.assertEqual(self.row('screening_response_recoveries'), journal)
        self.assertIsNone(self.row('research_browser_responses'))
        self.assertEqual(self.case.finances(), finances)

    def test_repeated_mixed_selection_requires_ended_evidence_and_retires_without_an_output(self):
        envelope=self.reviewed_exclusion(partial=True)
        before=tuple(self.case.db.iterdump())
        with self.assertRaises(Review):
            self.recover(envelope, now=self.old_age + 200, catalog=self.case.catalog)
        self.assertEqual(tuple(self.case.db.iterdump()),before)
        unended=copy.deepcopy(envelope)
        del unended['observation']['screening_ended_return']
        self.case.seal(unended)
        self.assert_never_retires(unended)
        finances=self.case.finances()
        self.assertEqual(self.recover(envelope),'NOEXEC')
        self.assertIsNone(self.row('research_browser_responses'))
        self.assertIsNone(self.row('api_requests')['output'])
        self.assertEqual(self.case.finances(),finances)
        receipt=self.row('screening_response_recoveries')
        self.assertEqual(json.loads(receipt['proof'])['retirement']['selected_symbols'],['AAVEUSDT','XLMUSDT'])
        self.assertEqual(self.recover(envelope,now=generic.NOW+75),'NOEXEC')
        self.assertEqual(self.row('screening_response_recoveries'),receipt)

    def test_malformed_mixed_replacement_retires_once_without_accepting_either_coin(self):
        envelope = self.reviewed_exclusion(malformed=True)
        finances = self.case.finances()
        self.assertEqual(self.recover(envelope), 'NOEXEC')
        journal = self.row('screening_response_recoveries')
        seal = json.loads(journal['proof'])['retirement']
        self.assertEqual(seal['kind'], recovery.MALFORMED_NOEXEC)
        self.assertFalse(seal['canonical_result'])
        self.assertEqual(self.row('api_requests')['failure_code'], recovery.MALFORMED_REASON)
        self.assertIsNone(self.row('research_browser_responses'))
        self.assertEqual(self.recover(envelope, now=generic.NOW + 75), 'NOEXEC')
        self.assertEqual(self.case.finances(), finances)

    def test_unreadable_third_reply_retired_only_with_exact_closed_followup(self):
        e = self.reviewed_exclusion(unreadable=True)
        wrong = copy.deepcopy(e)
        wrong['observation']['rows'][2]['text'] += ' Tambahan lain.'
        self.assert_never_retires(self.case.seal(wrong))
        finances = self.case.finances()
        self.assertEqual(self.recover(e), 'NOEXEC')
        journal = self.row('screening_response_recoveries')
        seal = json.loads(journal['proof'])['retirement']
        self.assertEqual(seal['kind'], recovery.UNREADABLE_CLARIFICATION_NOEXEC)
        self.assertEqual(self.row('api_requests')['failure_code'], 'NEUROBRO_INPUT_UNREADABLE')
        self.assertEqual(len(seal['review_sha256s']), 3)
        self.assertIsNone(self.row('research_browser_responses'))
        self.assertEqual(self.recover(e, now=generic.NOW + 61),'NOEXEC')
        self.assertEqual(self.case.finances(), finances)

    def test_malformed_reply_requires_exact_proof_and_must_be_expired(self):
        e = self.reviewed_exclusion(malformed=True)
        for damage in ('missing_review', 'open_send', 'foreign_room'):
            with self.subTest(damage=damage):
                changed = copy.deepcopy(e)
                proof = changed['observation']
                if damage == 'missing_review':
                    proof['review_receipts'].pop()
                elif damage == 'open_send':
                    proof['operation_scope']['unmatched_intents'] = ['unknown']
                else:
                    proof['room_witness']['journal_url_matches'] = False
                self.assert_never_retires(self.case.seal(changed))
        self.case.db.execute('UPDATE api_requests SET created=? WHERE operation=?',
            (generic.NOW - 90, self.operation))
        self.assert_never_retires(e)

    def test_reviewed_followup_with_missing_review_edited_question_or_uncertain_send_remains_unknown(self):
        envelope = self.reviewed_exclusion()
        for damage in ('review', 'question', 'send'):
            damaged = copy.deepcopy(envelope)
            proof = damaged['observation']
            if damage == 'review':
                proof['review_receipts'].pop()
            elif damage == 'question':
                proof['rows'][2]['text'] += 'different'
            else:
                ended = proof['screening_ended_return']
                ended['value']['followup_intent_sha256'] = ['a' * 64]
                raw = recovery._wire(ended['value'], ascii=True)
                ended.update(bytes=len(raw.encode()), sha256=recovery._sha(raw))
            with self.subTest(damage=damage):
                self.assert_never_retires(self.case.seal(damaged))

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
