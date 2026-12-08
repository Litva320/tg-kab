import unittest
from datetime import datetime, timezone

from kab_bot.classifier import classify
from kab_bot.locations import LOCATIONS
from kab_bot.models import FactType


NOW = datetime(2026, 8, 9, 12, 0, tzinfo=timezone.utc)


class ClassifierTests(unittest.TestCase):
    def test_launch_for_yunakivka(self):
        candidate = classify("❗️Пуски КАБ в напрямку Юнаківської громади", NOW)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.fact_type, FactType.DIRECTION)
        self.assertIn("Юнаківська громада", candidate.location_labels)

    def test_russian_spelling_for_sumy_is_supported(self):
        candidate = classify("КАБ на Сумы", NOW)
        self.assertIsNotNone(candidate)
        self.assertIn("Суми", candidate.location_labels)

    def test_all_three_communities_are_supported(self):
        for text in ("КАБ на Сумську громаду", "КАБ на Хотінь", "КАБ на Юнаківку"):
            self.assertIsNotNone(classify(text, NOW), text)

    def test_every_settlement_in_the_three_communities_is_supported(self):
        self.assertEqual(len(LOCATIONS), 50)
        for location in LOCATIONS:
            candidate = classify("Пуск КАБ на " + location.canonical, NOW)
            self.assertIsNotNone(candidate, location.canonical)

    def test_other_community_is_rejected(self):
        self.assertIsNone(classify("Пуски КАБ в напрямку Краснопільської громади", NOW))
        self.assertIsNone(classify("Пуски КАБ на Сумщину", NOW))

    def test_unrelated_news_is_rejected(self):
        self.assertIsNone(classify("У Сумах було чути вибух", NOW))
        self.assertIsNone(classify("Активність ворожої тактичної авіації", NOW))
        self.assertIsNone(classify("Шахед курсом на Суми", NOW))
        self.assertIsNone(classify("Впала ФПВ", NOW))
        self.assertIsNone(classify("Впала FPV", NOW))
        self.assertIsNone(classify("Влучання КАБів у Сумах", NOW))
        self.assertIsNone(classify("Суми в укритті, КАБи", NOW))

    def test_fall_update_is_classified(self):
        candidate = classify("Попередні впали", NOW)
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.fact_type, FactType.FALL)
        self.assertFalse(candidate.has_kab_term)
        self.assertFalse(candidate.has_explicit_location)

    def test_out_of_scope_direction_is_marked_explicit(self):
        candidate = classify(
            "Повторні пуски КАБів: вектор Есмань-Глухів (громади)\nПопередні впали",
            NOW,
        )
        # The whole unrelated context is now rejected during extraction.
        self.assertIsNone(candidate)

    def test_known_out_of_scope_place_is_marked_explicit_without_direction_word(self):
        self.assertIsNone(classify("Есмань. Попередні впали", NOW))


if __name__ == "__main__":
    unittest.main()
