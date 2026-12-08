import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kab_bot.classifier import analyze, classify_all
from kab_bot.database import Database
from kab_bot.models import SourceMessage
from kab_bot.pipeline import Pipeline


NOW = datetime(2026, 10, 21, 10, 41, 58, tzinfo=timezone.utc)
# Вигаданий допис-спогад: свіжа публікація про давню подію не є поточною загрозою.
HISTORICAL_POST = (
    'На початку літа я поїхав до Сум.\n\n'
    'За кілька днів до цього ворог вдарив КАБами по житлових будинках.\n\n'
    'Очевидець розповів, що того дня був на позиціях. '
    'Коли побачив на «Віражі» КАБ у напрямку Сум, одразу зателефонував додому.\n\n'
    'Після цієї зустрічі я довго думав, що можна сказати людям.'
)


class FilterContextTests(unittest.TestCase):
    def test_freshly_published_recollection_is_not_a_current_alert(self):
        candidates, decisions = analyze(HISTORICAL_POST, NOW)
        self.assertEqual(candidates, ())
        self.assertTrue(any(reason == 'historical_context' for _, reason in decisions))

    def test_narrative_fragment_is_rejected_without_surrounding_story(self):
        for text in [
            'Коли побачив на «Віражі» КАБ у напрямку Сум, одразу зателефонував додому.',
            'Він згадує: «КАБи летять на Суми».',
            'Очевидець розповів: «КАБи летять на Суми».',
            '«Зайшла в підвал, бо кричало «КАБи на місто»: у Сумах російська авіабомба вбила двох людей.',
        ]:
            with self.subTest(text=text):
                self.assertEqual(classify_all(text, NOW), ())

    def test_historical_heading_scopes_following_operational_looking_quotes(self):
        for heading in [
            'На початку літа сталася трагедія.',
            'Минулого тижня.',
            'Два місяці тому.',
            'Вчора.',
            'У день трагедії.',
        ]:
            text = heading + '\n«КАБи летять на Суми».\nКурс на Хотінь.\nПопередні впали.'
            with self.subTest(heading=heading):
                self.assertEqual(classify_all(text, NOW), ())

    def test_advice_and_conditional_examples_are_not_alerts(self):
        for text in [
            'Люди, реагуйте, коли летять КАБи курсом на Суми.',
            'Якщо КАБи летять на Суми, йдіть в укриття.',
            'Ще раз наголошую за КАБи: як тільки напрямок Хотінь, Юнаківка, не чекайте.',
            'Закликаємо вас реагувати на усі КАБи, які йдуть з напрямків: Хотінь, Юнаківка.',
        ]:
            with self.subTest(text=text):
                self.assertEqual(classify_all(text, NOW), ())

    def test_old_quotes_cannot_reset_history_with_current_sounding_words(self):
        for quote in [
            '«Зараз КАБи летять на Суми»',
            '«Увага! Зараз КАБи летять на Суми»',
            '"Увага! Зараз КАБи летять на Суми"',
            '“Увага! Зараз КАБи летять на Суми”',
        ]:
            with self.subTest(quote=quote):
                self.assertEqual(classify_all('Вчора.\n' + quote, NOW), ())

    def test_aftermath_news_cannot_create_a_launch_or_direction(self):
        for text in [
            'Нагадаємо, сьогодні десь о 9 ранку військові рф вдарили 4 КАБами в Сумах.',
            'О 14.00 росія знову нанесла по Сумах масований авіаудар 6-ма КАБами.',
            'Через атаки КАБами у Сумах поранені семеро людей.',
        ]:
            with self.subTest(text=text):
                self.assertEqual(classify_all(text, NOW), ())

    def test_clear_current_reports_keep_their_meaning(self):
        for text in [
            'КАБ на Суми',
            'Кияниця КАБи',
            'Пустили КАБи на Суми',
            'Другі пустили летять поки на болотах напрям Юнаківка / Кияниця',
            'КАБи пролетіли ДКУ, курс на Суми',
            'Щойно побачив КАБ у напрямку Сум',
            'КАБи падають над Сумами',
            'КАБи впали у Сумах',
            'Повідомляють про пуски КАБ на Суми',
            'Загроза КАБ для Сум',
            'Реагуйте, КАБи летять на Суми',
            'КАБи летять на Суми, якщо змінять курс - повідомимо',
        ]:
            with self.subTest(text=text):
                self.assertTrue(classify_all(text, NOW))

    def test_explicit_current_section_after_history_remains_eligible(self):
        for current in ['Зараз КАБи летять на Хотінь', 'UPD: Пуск КАБ на Хотінь']:
            with self.subTest(current=current):
                candidates = classify_all('Вчора.\nКАБи на Суми.\n\n' + current, NOW)
                self.assertEqual(len(candidates), 1)
                self.assertEqual(candidates[0].location_labels, ('Хотінь',))

    def test_current_clause_after_history_uses_only_its_own_location(self):
        candidates = classify_all('Вчора КАБи на Суми, а зараз КАБи летять на Хотінь', NOW)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].location_labels, ('Хотінь',))

    def test_comparison_with_previous_course_does_not_mean_historical_time(self):
        candidates = classify_all('❗️КАБи курсом як і минулі, наразі на Біловоди', NOW)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].location_labels, ('Біловоди',))

    def test_current_position_clause_keeps_the_kab_subject_and_border_position(self):
        candidates = classify_all('💣КАБи вектор на Храпівщину, Кияницю, зараз підлітають до ДКУ', NOW)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(set(candidates[0].location_labels), {'Храпівщина', 'Кияниця'})
        self.assertEqual(candidates[0].position_relation, 'border_approaching')

    def test_ignored_advice_keeps_weaponless_course_safety_checks(self):
        for text in [
            'Пролітають Вакалівщину. Якщо Суми - 2 хвилини',
            'Суми укриття, реактивний повз Вільшанку в бік міста. Якщо прямий курс - до 5 хвилин',
            'Долітають до кордону, вектор ЛБЗ (Храпівщина). Не на Суми, якщо не реактивні\n\nSUMY GO • Написати нам',
        ]:
            with self.subTest(text=text):
                self.assertEqual(classify_all(text, NOW), ())

    def test_history_after_current_report_does_not_suppress_current_report(self):
        candidates = classify_all('КАБи летять на Хотінь.\n\nВчора.\nКАБи на Суми.', NOW)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].location_labels, ('Хотінь',))


class LocalSender:
    chat_ids = (1,)

    def __init__(self):
        self.messages = []

    async def send_to(self, chat_id, text):
        self.messages.append(text)


class FilterPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / 'test.db')
        self.sender = LocalSender()
        self.pipeline = Pipeline(self.database, self.sender)

    async def asyncTearDown(self):
        self.database.close()
        self.temp.cleanup()

    async def report(self, text, message_id=1, reply=0):
        at = NOW + timedelta(seconds=message_id)
        return await self.pipeline.handle(SourceMessage('source', message_id, text, at, at, False, reply), at)

    async def test_incident_creates_no_wave_notification_or_delivery(self):
        result = await self.report(HISTORICAL_POST)
        self.assertEqual(result.queued, 0)
        self.assertEqual(self.sender.messages, [])
        for table in ['waves', 'notifications', 'deliveries']:
            self.assertEqual(self.database.connection.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0)
        self.assertTrue(self.database.connection.execute("SELECT 1 FROM decisions WHERE reason='historical_context'").fetchone())
        self.assertTrue((await self.report('Пуск КАБ на Суми', 2)).sent)

    async def test_old_fall_quote_does_not_close_a_current_wave(self):
        await self.report('Пуск КАБ на Суми')
        result = await self.report('Вчора.\nПопередні впали.', 2, reply=1)
        self.assertFalse(result.sent)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertEqual(self.database.connection.execute('SELECT active FROM wave_targets').fetchone()[0], 1)

    async def test_old_weapon_context_cannot_bind_a_current_weaponless_course(self):
        text = 'Вчора.\nПуск КАБ на Суми.\n\nЗараз курс на Хотінь.'
        self.assertFalse((await self.report(text)).sent)
        self.assertEqual(self.sender.messages, [])

    async def test_current_section_still_dispatches_immediately(self):
        text = 'Вчора.\nКАБи летять на Суми.\n\nЗараз Пуск КАБ на Хотінь.'
        result = await self.report(text)
        self.assertTrue(result.sent)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertIn('Хотінь', result.text)
        self.assertNotIn('Суми', result.text)

    async def test_ignored_background_cannot_hide_mixed_weapon_context(self):
        await self.report('Пуск КАБ на Суми')
        result = await self.report('Курс на Хотінь. Вчора шахед на Суми.', 2, reply=1)
        self.assertFalse(result.sent)
        self.assertEqual(len(self.sender.messages), 1)
