"""Regressions for HOLD decisions and exact repeated refreshes."""
import hashlib
import unittest

from agent.native_analysis_receipt import digest, question_was_answered
from agent.neurobro_reply import author_market_hold, parse_analysis_reply


class FinalHoldTests(unittest.TestCase):
    summary = '\n\n{"COIN":"DYDXUSDT","ARAH":"HOLD","ENTRY":null,"TP":null,"SL":null}'

    def test_explicit_rejection_of_both_sides_does_not_trigger_refresh(self):
        text = 'Tidak ada entry LONG maupun SHORT.' + self.summary
        self.assertEqual(parse_analysis_reply(text, 'DYDXUSDT')['side'], 'HOLD')
        self.assertTrue(author_market_hold(text, 'DYDXUSDT'))

    def test_does_not_accept_an_affirmative_setup_or_unreadable_input(self):
        for reason in (
                'LONG layak dibuka sekarang.',
                'Jika arah turun, HOLD.',
                'CSV tidak terbaca.',
                'Tidak ada entry LONG. SHORT layak dibuka sekarang.'):
            with self.subTest(reason=reason):
                self.assertFalse(author_market_hold(reason+self.summary, 'DYDXUSDT'))


class RefreshReplayTests(unittest.TestCase):
    generic = ('Aku kirim chart 1H/15M dan CSV terbaru untuk coin yang sama. '
               'Perbarui keputusan berdasarkan kondisi terkini.')

    def test_exact_generic_refresh_already_answered_with_bound_intent(self):
        for question,expected in ((self.generic, True), ('Bagaimana kalau SL di struktur?', False)):
            with self.subTest(question=question):
                payload={'operation':'robot:analysis:DYDXUSDT','request_sha256':'a'*64,
                         'output_schema':{'required':['symbol','side']},
                         'context':{'symbol':'DYDXUSDT','fetched_at':1}}
                rows=[{'role':'user','text':'Analisis DYDXUSDT'},
                      {'role':'assistant','text':'Jawaban awal','complete':True},
                      {'role':'user','text':question},
                      {'role':'assistant','text':'Sudah aku jawab','complete':True}]
                def hashed(text):
                    return hashlib.sha256(text.encode()).hexdigest()
                intent={'kind':'NATIVE_200_CHART_FOLLOWUP','operation':payload['operation'],
                        'request_sha256':payload['request_sha256'],'original_payload_sha256':digest(payload),
                        'followup_context_sha256':digest({'symbol':'DYDXUSDT','fetched_at':2}),
                        'followup_prompt_sha256':hashed(question),'initial_reply_sha256':hashed(rows[1]['text']),
                        'initial_turns_sha256':digest(rows[:2])}
                args={'context':{'symbol':'DYDXUSDT','fetched_at':3},'rendered_question':question}
                self.assertEqual(question_was_answered(payload,rows,intents=[intent],**args),expected)
                self.assertFalse(question_was_answered(payload,rows,intents=[],**args))
                rows[-1]['complete']=False
                self.assertFalse(question_was_answered(payload,rows,intents=[intent],**args))
