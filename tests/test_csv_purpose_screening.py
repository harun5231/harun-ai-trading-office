"""A CSV purpose caveat does not waive the native material checks."""
import unittest
from agent.neurobro_reply import parse_screening_reply, ReplyIncomplete, screening_input_unreadable, _TECHNICAL


class ScreeningCsvPurposeTest(unittest.TestCase):
    tail = '\n\n{"SYMBOLS":["ZECUSDT","DOGEUSDT"]}'
    selected = {"symbols": ["ZECUSDT", "DOGEUSDT"]}

    def test_non_entry_purpose_is_not_report_of_broken_csv(self):
        for text in (
            "Dua kandidat untuk analisis chart/CSV lanjutan, bukan sinyal entry.",
            "Pilihan untuk analisis chart dan CSV, bukan rekomendasi entry.",
            "Pilihan untuk analisis chart/CSV tambahan, bukan saran entry.",
            "Pilihan untuk analisis chart/CSV) bukan sinyal entry.",
            "Pilihan untuk analisis chart/CSV — bukan langsung entry.",
            "Pilihan final tetap ZEC dan LINK untuk chart dan CSV - bukan untuk langsung entry.",
            "Untuk dikirim ke analisis chart dan CSV, pilihan saya ASTER dan SUI - bukan rekomendasi untuk langsung membuka posisi.",
            "Analisis chart/CSV — bukan untuk langsung membuka posisi.",
            "Dua ini kupilih untuk analisis chart/CSV lo, bukan sinyal entry - keputusan menunggu lampiran.",
        ):
            with self.subTest(text=text):
                self.assertTrue(_TECHNICAL.search(text))
                self.assertEqual(parse_screening_reply(text + self.tail), self.selected)

    def test_real_material_issue_stays_blocked(self):
        for text in (
            "Untuk analisis chart/CSV lanjutan, bukan sinyal entry. CSV belum terbaca.",
            "CSV yang dikirim bukan file yang diminta.",
            "Untuk analisis chart dan CSV, pilihan saya ASTER dan SUI - bukan file yang sesuai.",
            "Chart dan CSV - bukan untuk langsung entry. CSV belum terbaca.",
            "Lampiran CSV salah; chart dan CSV - bukan untuk langsung entry.",
            "Chart dan CSV - bukan untuk langsung entry karena CSV tidak lengkap.",
            "Chart dan CSV tidak tersedia, bukan untuk langsung entry.",
            "Chart dan CSV - bukan untuk langsung entry. File CSV yang berbeda.",
            "Belum ada CSV. Untuk analisis chart/CSV, bukan sinyal entry.",
            "Untuk analisis chart/CSV yang salah, bukan sinyal entry.",
            "Untuk analisis chart/CSV, bukan sinyal entry karena CSV yang salah.",
            "Untuk analisis chart/CSV, bukan file yang aku minta.",
            "Untuk analisis chart/CSV lo, bukan sinyal entry - keputusan: CSV belum terbaca.",
        ):
            with self.subTest(text=text):
                self.assertTrue(screening_input_unreadable(text))
                with self.assertRaisesRegex(ReplyIncomplete, "NEUROBRO_INPUT_UNREADABLE"):
                    parse_screening_reply(text + self.tail)

    def test_invalid_or_duplicate_final_stays_refused(self):
        for body in ('{"SYMBOLS":["ZECUSDT","ZECUSDT"]}', '{"SYMBOLS":["ZECUSDT","no coin"]}'):
            with self.subTest(body=body), self.assertRaises(ReplyIncomplete):
                parse_screening_reply("Untuk analisis chart/CSV, bukan sinyal entry.\n" + body)

    def test_empty_input_keeps_prior_behavior(self):
        self.assertFalse(screening_input_unreadable(" "))
