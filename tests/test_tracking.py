import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kab_bot.classifier import classify_all
from kab_bot.database import Database
from kab_bot.models import FactType, SourceMessage
from kab_bot.pipeline import Pipeline


NOW = datetime(2026, 10, 5, 12, tzinfo=timezone.utc)


class Sender:
    chat_ids = (1,)

    def __init__(self):
        self.messages = []

    async def send_to(self, chat_id, text):
        self.messages.append(text)


class TrackingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'test.db'
        self.db = Database(self.path)
        self.sender = Sender()
        self.pipeline = Pipeline(self.db, self.sender)
        self.index = 0

    async def asyncTearDown(self):
        self.db.close()
        self.temp.cleanup()

    async def report(self, text, seconds=0, channel='a', message_id=None, reply=0, edited=False, received=None):
        self.index += 1
        at = NOW + timedelta(seconds=seconds)
        now = NOW + timedelta(seconds=received) if received is not None else at
        return await self.pipeline.handle(SourceMessage(channel, message_id or self.index, text, at, now, edited, reply), now)

    def waves(self):
        return self.db.connection.execute('SELECT count(*) FROM waves').fetchone()[0]

    def latest_wave(self):
        return self.db.connection.execute('SELECT wave_id FROM notifications ORDER BY id DESC LIMIT 1').fetchone()[0]

    async def test_numbered_second_launch_confirmations_do_not_create_third_launch(self):
        await self.report('Пуск КАБ на Суми')
        second = await self.report('Другий пуск КАБ на Суми', 30)
        self.assertEqual(self.db.details(self.latest_wave())['launch_number'], 2)
        for text, channel, seconds in [('2-й пуск КАБ на Суми', 'b', 200), ('Другий пуск КАБ на Суми', 'a', 210)]:
            self.assertTrue((await self.report(text, seconds, channel)).duplicate)
        self.assertEqual(self.waves(), 2)
        self.assertEqual(len(self.sender.messages), 2)
        third = await self.report('Третій пуск КАБ на Суми', 220)
        self.assertEqual(self.db.details(self.latest_wave())['launch_number'], 3)
        self.assertEqual(self.waves(), 3)

    async def test_repeat_number_and_route_survive_restart(self):
        await self.report('Пуск КАБ на Суми')
        await self.report('Повторний пуск КАБ на Суми', 30)
        self.db.close()
        self.db = Database(self.path)
        self.pipeline = Pipeline(self.db, self.sender)
        confirmation = await self.report('Другий пуск КАБ на Суми', 200, 'b')
        self.assertTrue(confirmation.duplicate)
        self.assertEqual(len(self.sender.messages), 2)

    async def test_cross_source_route_uses_number_and_separates_position_from_destination(self):
        await self.report('Пуск КАБ на Суми')
        await self.report('Другий пуск КАБ на Суми', 30)
        result = await self.report('Другий пуск КАБ над Юнаківкою, курс на Суми', 60, 'b')
        self.assertIn('Над: Юнаківка', result.text)
        self.assertIn('Напрямок: Суми', result.text)
        self.assertTrue(result.text.startswith('КАБи'))
        result = await self.report('КАБ біля Кияниці, курс на Суми', 90, 'b')
        self.assertEqual([row['label'] for row in self.db.route(2, 'position')], ['Юнаківка', 'Кияниця'])
        self.assertEqual(self.latest_wave(), 2)
        self.assertEqual(self.waves(), 2)
        self.assertTrue((await self.report('КАБ поблизу Кияниці, напрямок на Суми', 100, 'c')).duplicate)

    async def test_terse_reports_are_updates_without_claiming_a_launch_or_exact_position(self):
        first = await self.report('Кияниця КАБи')
        second = await self.report('Могриця КАБи', 30)
        self.assertEqual(self.waves(), 1)
        self.assertNotIn('Пуск КАБ', first.text)
        self.assertNotIn('Повідомлене місце', second.text)
        self.assertEqual([row['label'] for row in self.db.route(1, 'direction')], ['Кияниця', 'Могриця'])

    async def test_quantity_refinement_is_sent_once_and_unknown_count_does_not_reset_it(self):
        await self.report('Пуск КАБ на Суми')
        result = await self.report('2 КАБ на Суми', 20, 'b')
        self.assertIn('КАБи (2)', result.text)
        self.assertTrue(result.text.startswith('КАБи'))
        self.assertTrue((await self.report('КАБ курсом на Суми', 30, 'c')).duplicate)
        self.assertTrue((await self.report('2 КАБ на Суми', 40, 'a')).duplicate)
        self.assertEqual(self.db.details(1)['count'], 2)
        self.assertEqual(len(self.sender.messages), 2)

    async def test_count_range_is_preserved(self):
        result = await self.report('7-8 КАБ курсом на Суми')
        self.assertIn('КАБи летять (7–8)', result.text)
        self.assertTrue((await self.report('7–8 КАБ у напрямку Сум', 20, 'b')).duplicate)

    async def test_reply_with_no_weapon_term_is_bound_to_the_referenced_launch(self):
        await self.report('Пуск КАБ на Юнаківку', message_id=10)
        await self.report('Повторний пуск КАБ на Суми', 20, message_id=11)
        result = await self.report('Курс на Кияницю', 40, reply=10)
        self.assertEqual(self.latest_wave(), 1)
        self.assertIn('Кияниця', result.text)
        self.assertEqual(self.waves(), 2)

    async def test_unbound_course_and_mixed_weapon_continuations_are_rejected(self):
        await self.report('КАБ на Суми')
        for text in ['Курс на Хотінь', 'КАБ на Суми. Шахед на Хотінь. Курс на Кияницю']:
            result = await self.report(text, 20, 'b')
            self.assertFalse(result.sent)
        self.assertEqual(len(self.sender.messages), 1)

    async def test_same_post_explicit_kab_binds_its_course_continuation(self):
        result = await self.report('Пуск КАБ на Юнаківку. Курс на Кияницю')
        self.assertEqual(self.waves(), 1)
        self.assertIn('Кияниця', result.text)

    async def test_parallel_places_in_one_report_produce_one_notification(self):
        result = await self.report('Кияниця / Іволжанське КАБи')
        self.assertEqual(result.queued, 1)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertIn('Кияниця', result.text)
        self.assertIn('Іволжанське', result.text)
        self.assertNotIn('→', result.text)
        self.assertTrue((await self.report('Кияниця КАБи', 20, 'b')).duplicate)

    async def test_first_and_second_groups_in_one_realistic_post_stay_separate(self):
        result = await self.report('Одні КАБи пролетіли ДКУ у бік Кияниця / Храпівщина\nДругі пустили летять поки на болотах напрям Юнаківка / Кияниця')
        self.assertEqual(result.queued, 2)
        self.assertEqual(self.waves(), 2)
        self.assertIn('Храпівщина', self.sender.messages[0])
        self.assertIn('Юнаківка', self.sender.messages[1])
        self.assertEqual(self.db.details(self.latest_wave())['launch_number'], 2)

    async def test_multiple_active_launches_do_not_inherit_unrelated_new_place(self):
        await self.report('Пуск КАБ на Юнаківку')
        await self.report('Повторний пуск КАБ на Суми', 20)
        result = await self.report('КАБ курсом на Хотінь', 40)
        self.assertEqual(self.latest_wave(), 3)
        self.assertNotIn('Напрямки в повідомленнях', result.text)
        self.assertNotIn('Пуск у цій серії', result.text)

    async def test_multiple_matching_repeats_do_not_spawn_an_extra_wave(self):
        await self.report('Повторний пуск КАБ на Суми')
        await self.report('Ще КАБ на Суми', 30)
        result = await self.report('Повторний пуск КАБ на Суми', 40, 'b')
        self.assertFalse(result.sent)
        self.assertEqual(self.waves(), 2)

    async def test_late_numbered_position_does_not_reverse_route(self):
        await self.report('Другий пуск КАБ над Юнаківкою, курс на Суми')
        await self.report('Другий пуск КАБ біля Кияниці, курс на Суми', 60)
        late = await self.report('Другий пуск КАБ над Могрицею, курс на Суми', 30, 'b', received=90)
        self.assertTrue(late.duplicate)
        self.assertEqual(self.db.details(1)['position_labels'], ('Кияниця',))
        self.assertEqual(len(self.sender.messages), 2)

    async def test_fall_closes_current_position_and_destination(self):
        await self.report('Другий пуск КАБ над Юнаківкою, курс на Суми')
        await self.report('КАБ біля Кияниці, курс на Суми', 30)
        await self.report('КАБи впали в Сумах', 60)
        active = self.db.connection.execute('SELECT count(*) FROM wave_targets WHERE active=1').fetchone()[0]
        self.assertEqual(active, 0)
        self.assertTrue((await self.report('Другий пуск КАБ на Суми', 90, 'b')).duplicate)
        self.assertTrue((await self.report('Новий пуск КАБ на Суми', 100)).sent)

    async def test_repeat_edit_with_new_target_keeps_one_wave(self):
        await self.report('Другий пуск КАБ на Суми', message_id=10)
        await self.report('Другий пуск КАБ на Хотінь', 20, message_id=10, edited=True)
        self.assertEqual(self.waves(), 1)

    async def test_numbered_fall_closes_only_its_launch(self):
        await self.report('Пуск КАБ на Суми')
        await self.report('Другий пуск КАБ на Суми', 30)
        result = await self.report('Другий пуск КАБ: впали в Сумах', 60, 'b')
        self.assertEqual(self.latest_wave(), 2)
        self.assertEqual(self.db.connection.execute('SELECT active FROM wave_targets WHERE wave_id=1').fetchone()[0], 1)
        self.assertEqual(self.db.connection.execute('SELECT active FROM wave_targets WHERE wave_id=2').fetchone()[0], 0)

    async def test_reply_fall_after_route_progression_keeps_its_launch(self):
        await self.report('Пуск КАБ на Юнаківку', message_id=10)
        await self.report('КАБ курсом на Кияницю', 30)
        result = await self.report('Попередні впали', 60, reply=10)
        self.assertIn('Останній напрямок: Кияниця', result.text)
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM wave_targets WHERE active=1').fetchone()[0], 0)

    async def test_v2_migration_preserves_delivery_and_does_not_replay(self):
        await self.report('Пуск КАБ на Суми')
        with self.db.connection:
            self.db.connection.execute('DROP TABLE wave_details')
            self.db.connection.execute('DROP TABLE route_steps')
            self.db.set_meta('schema_version', '2')
        self.db.close()
        self.db = Database(self.path)
        self.pipeline = Pipeline(self.db, self.sender)
        self.assertEqual(self.db.get_meta('schema_version'), '4')
        self.assertTrue((await self.report('КАБ курсом на Суми', 30, 'b')).duplicate)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertEqual(self.db.connection.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        self.assertEqual(self.db.connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    async def test_real_community_ellipsis_and_cross_source_confirmation(self):
        result = await self.report('❗️Пуски КАБ в напрямку Юнаківської, Хотінської громади⚠️')
        self.assertIn('Юнаківська громада', result.text)
        self.assertIn('Хотінська громада', result.text)
        self.assertEqual(result.queued, 1)
        self.assertTrue((await self.report('❗️Пуски КАБів: вектор Хотінь-Юнаківка (громади)', 12, 'b')).duplicate)

    async def test_approaching_then_over_same_place_is_one_update_each_across_restart(self):
        await self.report('Другий пуск КАБ на Зелений Гай, Суми')
        result = await self.report('💣Другі КАБи підлітають до Храпівщини попереднім курсом на Зелений Гай, Суми⚠️', 20, 'b')
        self.assertIn('Наближаються до: Храпівщина', result.text)
        self.assertIn('Напрямок: Зелений Гай, Суми', result.text)
        self.db.close()
        self.db = Database(self.path)
        self.pipeline = Pipeline(self.db, self.sender)
        self.assertTrue((await self.report('Другі КАБи підлітають до Храпівщини, курс на Зелений Гай, Суми', 25, 'c')).duplicate)
        result = await self.report('Другі КАБи над Храпівщиною, курс на Зелений Гай, Суми', 30, 'c')
        self.assertIn('Над: Храпівщина', result.text)
        self.assertTrue((await self.report('Другі КАБи над Храпівщиною, курс на Зелений Гай, Суми', 40, 'd')).duplicate)
        self.assertEqual(len(self.sender.messages), 3)
        self.assertEqual(self.waves(), 1)

    async def test_falling_is_not_fallen_and_locationless_fall_closes_alternative_targets(self):
        await self.report('Пуск КАБ на Юнаківку / Хотінь')
        falling = await self.report('КАБи падають', 20)
        self.assertTrue(falling.text.startswith('КАБи падають'))
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM wave_targets WHERE active=1').fetchone()[0], 2)
        self.assertTrue((await self.report('КАБи падають', 25, 'b')).duplicate)
        fallen = await self.report('КАБи впали', 30)
        self.assertTrue(fallen.text.startswith('КАБи впали'))
        self.assertIn('Останній напрямок:', fallen.text)
        self.assertNotIn('Район:', fallen.text)
        self.assertIn('Хотінь', fallen.text)
        self.assertIn('Юнаківка', fallen.text)
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM wave_targets WHERE active=1').fetchone()[0], 0)
        self.assertFalse((await self.report('КАБи падають', 40)).sent)
        self.assertTrue((await self.report('КАБи впали', 45, 'c')).duplicate)
        self.assertEqual(len(self.sender.messages), 3)

    async def test_single_post_combines_launch_position_and_course_without_delay(self):
        result = await self.report('Пуск КАБ на Юнаківку. КАБи над Кияницею, курс на Суми')
        self.assertEqual(result.queued, 1)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertIn('Над: Кияниця', result.text)
        self.assertIn('Напрямок: Суми', result.text)
        self.assertNotIn('Пуск КАБ', result.text)
        statuses = [r[0] for r in self.db.connection.execute('SELECT status FROM deliveries ORDER BY id')]
        self.assertEqual(statuses, ['superseded', 'delivered'])
        self.assertEqual(self.waves(), 1)

    async def test_single_post_final_fall_supersedes_its_earlier_launch(self):
        result = await self.report('Пуск КАБ на Юнаківку. КАБи над Кияницею, курс на Суми. КАБи впали')
        self.assertEqual(result.queued, 1)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertEqual(result.text, 'КАБи впали\nОстанній напрямок: Суми')
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM wave_targets WHERE active=1').fetchone()[0], 0)

    async def test_explicit_flight_after_launch_notifies_once(self):
        await self.report('Пуск КАБ на Суми')
        self.assertTrue((await self.report('КАБ летять на Суми', 20)).sent)
        self.assertTrue((await self.report('КАБ летять на Суми', 30, 'b')).duplicate)
        self.assertTrue((await self.report('Пуск КАБ на Суми', 40, 'c')).duplicate)
        self.assertEqual(len(self.sender.messages), 2)

    async def test_edited_post_adds_multiple_places_in_one_summary(self):
        await self.report('Пуск КАБ на Суми', message_id=10)
        result = await self.report('Пуск КАБ на Суми, Хотінь, Юнаківку', 20, message_id=10, edited=True)
        self.assertEqual(result.queued, 1)
        self.assertIn('Хотінь', result.text)
        self.assertIn('Юнаківка', result.text)
        self.assertNotIn('Суми', result.text)
        self.assertEqual(len(self.sender.messages), 2)

    async def test_reported_border_progression_does_not_invent_position(self):
        await self.report('Пуск КАБ у бік Юнаківка / Хотінь')
        result = await self.report('Курс КАБів у бік Юнаківки, пролетіли ДКУ', 20)
        self.assertIn('Перетнули кордон', result.text)
        self.assertIn('Напрямок: Юнаківка', result.text)
        result = await self.report('КАБ курсом на Кияницю', 30)
        self.assertIn('Останнє повідомлене місце: перетнули кордон', result.text)
        self.assertNotIn('Над: Кияниця', result.text)
        self.assertFalse((await self.report('КАБи пролетіли ДКУ курсом на Глухів', 40)).sent)

    async def test_v3_migration_preserves_relations_and_successful_deliveries(self):
        await self.report('Пуск КАБ на Суми')
        with self.db.connection:
            self.db.connection.execute('ALTER TABLE wave_details DROP COLUMN position_relation')
            self.db.connection.execute('ALTER TABLE wave_details DROP COLUMN stage')
            self.db.set_meta('schema_version', '3')
        self.db.close()
        self.db = Database(self.path)
        self.pipeline = Pipeline(self.db, self.sender)
        self.assertTrue((await self.report('Пуск КАБ на Суми', 20, 'b')).duplicate)
        self.assertEqual(len(self.sender.messages), 1)
        self.assertEqual(self.db.details(1)['position_relation'], '')


class TrackingClassifierTests(unittest.TestCase):
    def test_preparation_uncertainty_negation_and_unscoped_border_are_rejected(self):
        for text in ['Заходять на пуски КАБ по Сумському району',
                     'Заходять на пуски КАБ на Хотінську громаду',
                     'КАБи не падають над Сумами', 'Вчора КАБи падали у Сумах',
                     'Можливо КАБи падають у Сумах', 'КАБи підлітають до ДКУ',
                     'КАБи падають, Італмас з рф на Садки',
                     'КАБи пролетіли ДКУ курсом на Глухів']:
            with self.subTest(text=text):
                self.assertEqual(classify_all(text, NOW), ())

    def test_ordinals_are_not_confused_with_kab_quantity(self):
        for text, number, quantity in [('2-й пуск 3 КАБ на Суми', 2, 3), ('Пуск №3 КАБ на Суми', 3, 0), ('3 КАБ на Суми', 0, 3), ('2 пуски КАБ на Суми', 0, 0)]:
            with self.subTest(text=text):
                candidate = classify_all(text, NOW)[0]
                self.assertEqual(candidate.launch_number, number)
                self.assertEqual(candidate.count, quantity)

    def test_tentative_and_news_terse_lookalikes_are_rejected(self):
        for text in ['Кияниця КАБи?', 'Можливо КАБи над Сумами', 'Кияниця постраждала від КАБ',
                     'Суми згадували КАБ', 'Осоївка КАБи', '7-2 КАБ на Суми',
                     'КАБ не над Сумами', 'КАБ не прямує на Суми', 'КАБ не біля Хотіні']:
            with self.subTest(text=text):
                self.assertEqual(classify_all(text, NOW), ())

    def test_position_without_destination_does_not_invent_a_course(self):
        candidate = classify_all('КАБи над Юнаківкою', NOW)[0]
        self.assertEqual(candidate.position_labels, ('Юнаківка',))
        self.assertFalse(candidate.target_explicit)
        self.assertEqual(candidate.fact_type, FactType.DIRECTION)
