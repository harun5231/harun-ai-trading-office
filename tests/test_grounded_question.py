import unittest
from agent.native_browser_hook import _open_analysis_question
from agent.neurobro_reply import ReplyIncomplete


class GroundedQuestion(unittest.TestCase):
    def test_context_first_single_topic(self):
        answer = 'ZECUSDT, rejection di 15M. ENTRY 10, SL 11.'
        question = _open_analysis_question(
            'Mengenai rejection 15M, apa syarat ENTRY yang kamu maksud?', answer, None, True)
        self.assertEqual(question, 'Bagaimana kaitan rejection yang kamu sebutkan dengan ENTRY pada setup ini?')
        self.assertEqual(_open_analysis_question(question, answer, None, True), question)
        self.assertNotRegex(question, r'(?i)syarat|atau|hold|short|long|\d')

    def test_no_new_trigger_choice_or_multiple_drafts(self):
        for draft in ('Pada rejection, apa syarat ENTRY?', 'Dari wick apakah pilih HOLD atau ENTRY?',
                      'Mengenai wick, apa target ENTRY?', 'Pada wick apa ENTRY? Lalu SL?',
                      'Di 15M, apakah ENTRY?', 'Pada wick, apa pemicu ENTRY di 1H?'):
            with self.subTest(draft=draft),self.assertRaises(ReplyIncomplete):
                _open_analysis_question(draft,'Wick di 15M. ENTRY 10, SL 11.',None,True)
