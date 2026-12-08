import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kab_bot.database import Database
from kab_bot.models import SourceMessage
from kab_bot.pipeline import Pipeline


UTC = timezone.utc


class FakeSender:
    def __init__(self):
        self.messages = []

    async def send(self, text):
        self.messages.append(text)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.tempdir.name) / "test.sqlite3")
        self.sender = FakeSender()
        self.pipeline = Pipeline(self.database, self.sender)
        self.now = datetime(2026, 8, 9, 12, 0, tzinfo=UTC)

    def tearDown(self):
        self.database.close()
        self.tempdir.cleanup()

    def message(self, channel, message_id, text, age=0, edited=False):
        published = self.now - timedelta(minutes=age)
        return SourceMessage(channel, message_id, text, published, self.now, edited)

    def execute(self, source):
        return asyncio.run(self.pipeline.handle(source, self.now))

    def test_paraphrases_from_channels_are_sent_once(self):
        first = self.execute(self.message("sumygo", 1, "Пуск КАБ у напрямку Юнаківки"))
        second = self.execute(self.message("sumyregion", 2, "КАБи курсом на Юнаківку"))
        self.assertTrue(first.sent)
        self.assertTrue(second.duplicate)
        self.assertEqual(len(self.sender.messages), 1)

    def test_settlement_and_community_wording_are_one_fact(self):
        first = self.execute(self.message("sumygo", 1, "Пуск КАБ на Юнаківку"))
        second = self.execute(self.message("sumyregion", 2, "Пуски КАБ в напрямку Юнаківської громади"))
        self.assertTrue(first.sent)
        self.assertTrue(second.duplicate)
        self.assertEqual(len(self.sender.messages), 1)

    def test_two_different_settlements_remain_separate_facts(self):
        first = self.execute(self.message("sumygo", 1, "Пуск КАБ на Юнаківку"))
        second = self.execute(self.message("sumyregion", 2, "Пуск КАБ на Кияницю"))
        self.assertTrue(first.sent)
        self.assertTrue(second.sent)
        self.assertEqual(len(self.sender.messages), 2)

    def test_repeat_launch_is_sent(self):
        self.execute(self.message("sumygo", 1, "Пуск КАБ у напрямку Юнаківки"))
        result = self.execute(self.message("sumyregion", 2, "Повторні пуски КАБ на Юнаківку"))
        self.assertTrue(result.sent)
        self.assertEqual(len(self.sender.messages), 2)

    def test_stale_message_is_not_sent(self):
        result = self.execute(self.message("sumygo", 1, "Пуск КАБ на Суми", age=11))
        self.assertTrue(result.stale)
        self.assertEqual(self.sender.messages, [])

    def test_fall_update_is_sent_and_closes_event(self):
        self.execute(self.message("sumygo", 1, "Пуск КАБ на Суми"))
        result = self.execute(self.message("sumyregion", 2, "Попередні впали"))
        self.assertTrue(result.sent)
        self.assertIn("впали", self.sender.messages[-1])

    def test_out_of_scope_fall_does_not_inherit_active_event(self):
        self.execute(self.message("sumygo", 1, "Пуск КАБ на Хотінь"))
        result = self.execute(
            self.message(
                "sumyregion",
                2,
                "Повторні пуски КАБів: вектор Есмань-Глухів (громади)\nПопередні впали",
            )
        )
        self.assertFalse(result.sent)
        self.assertEqual(len(self.sender.messages), 1)

    def test_out_of_scope_community_fall_does_not_inherit_active_event(self):
        self.execute(self.message("sumygo", 1, "Пуск КАБ на Хотінь"))
        result = self.execute(
            self.message(
                "sumyregion",
                2,
                "Повторні пуски КАБ в напрямку Есманської громади\nПопередні впали",
            )
        )
        self.assertFalse(result.sent)
        self.assertEqual(len(self.sender.messages), 1)

    def test_other_weapon_fall_does_not_inherit_active_event(self):
        self.execute(self.message("sumygo", 1, "Пуск КАБ на Хотінь"))
        result = self.execute(self.message("sumyregion", 2, "Впала ФПВ"))
        self.assertFalse(result.sent)
        self.assertEqual(len(self.sender.messages), 1)

    def test_impact_report_does_not_become_new_launch(self):
        result = self.execute(self.message("sumyregion", 1, "Влучання КАБів у Сумах"))
        self.assertFalse(result.sent)
        self.assertEqual(self.sender.messages, [])

    def test_fall_for_disallowed_location_is_not_sent_without_active_event(self):
        result = self.execute(self.message("sumyregion", 1, "КАБи впали в Краснопіллі"))
        self.assertFalse(result.sent)
        self.assertEqual(self.sender.messages, [])


if __name__ == "__main__":
    unittest.main()
