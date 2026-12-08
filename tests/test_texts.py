import unittest

from kab_bot.texts import BOT_DESCRIPTION, BOT_SHORT_DESCRIPTION, WELCOME_TEXT


class BotTextsTests(unittest.TestCase):
    def test_disclaimer_is_in_profile_texts(self):
        self.assertIn("Автоматичний збір повідомлень про КАБ.", BOT_SHORT_DESCRIPTION)
        self.assertIn("Не є офіційним джерелом і не замінює повітряну тривогу!", BOT_DESCRIPTION)

    def test_welcome_bolds_only_second_sentence(self):
        self.assertEqual(
            WELCOME_TEXT,
            "Автоматичний збір повідомлень про КАБ.\n\n"
            "<b>Не є офіційним джерелом і не замінює повітряну тривогу!</b>",
        )


if __name__ == "__main__":
    unittest.main()
