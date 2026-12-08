import asyncio
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from kab_bot.classifier import classify_all
from kab_bot.database import Database
from kab_bot.locations import find_locations
from kab_bot.models import FactType, SourceMessage
from kab_bot.pipeline import Pipeline
from kab_bot.sender import BotApiSender, TelegramError
from kab_bot.runtime import ProcessLock, recover_channel, write_status

UTC = timezone.utc
NOW = datetime(2026,9,10,12,tzinfo=UTC)


class Sender:
    chat_ids = (1,2,3)
    def __init__(self):
        self.messages = []
        self.failures = {}
    async def send_to(self, chat_id, text):
        if chat_id in self.failures:
            raise self.failures[chat_id]
        self.messages.append((chat_id,text))


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)/'test.db'
        self.db = Database(self.path)
        self.sender = Sender()
        self.pipeline = Pipeline(self.db,self.sender)
        self.index = 0

    async def asyncTearDown(self):
        self.db.close()
        self.temp.cleanup()

    async def send(self,text,channel='a',minute=0,message_id=None,edited=False):
        self.index += 1
        at = NOW+timedelta(minutes=minute)
        message = SourceMessage(channel,message_id or self.index,text,at,at,edited)
        return await self.pipeline.handle(message,at)

    def delivered(self,chat_id=1):
        return [text for chat,text in self.sender.messages if chat==chat_id]

    async def test_delivery_failure_does_not_block_other_recipients(self):
        self.sender.failures[2] = TelegramError(403)
        await self.send('КАБ на Суми')
        self.assertEqual([x[0] for x in self.sender.messages],[1,3])
        self.assertEqual(self.db.connection.execute("SELECT status FROM deliveries WHERE chat_id=2").fetchone()[0],'failed')

    async def test_retry_survives_restart_without_resending_successes(self):
        self.sender.failures[2] = TimeoutError()
        await self.send('КАБ на Суми')
        self.db.close()
        self.db = Database(self.path)
        self.pipeline = Pipeline(self.db,self.sender)
        self.sender.failures.clear()
        await self.pipeline.dispatch(NOW+timedelta(seconds=5))
        self.assertEqual([x[0] for x in self.sender.messages],[1,3,2])

    async def test_duplicate_report_does_not_erase_pending_delivery(self):
        self.sender.failures[1] = TimeoutError()
        await self.send('КАБ на Суми')
        self.sender.failures.clear()
        result = await self.send('Пуск КАБ на Суми','b',minute=1)
        self.assertTrue(result.duplicate)
        self.assertEqual(len(self.delivered()),1)

    async def test_expired_pending_message_is_never_sent(self):
        self.sender.failures[1] = TimeoutError()
        await self.send('КАБ на Суми')
        self.sender.failures.clear()
        await self.pipeline.dispatch(NOW+timedelta(minutes=11))
        self.assertEqual(self.delivered(),[])
        self.assertEqual(self.db.connection.execute("SELECT status FROM deliveries WHERE chat_id=1").fetchone()[0],'expired')

    async def test_recipient_order_preserved_on_retry(self):
        self.sender.failures[1] = TimeoutError()
        await self.send('КАБ на Суми')
        await self.send('Повторний пуск КАБ на Суми',minute=1)
        self.sender.failures.clear()
        await self.pipeline.dispatch(NOW+timedelta(minutes=2))
        self.assertEqual(len(self.delivered()),2)
        self.assertTrue(self.delivered()[0].startswith('Пуск'))
        self.assertTrue(self.delivered()[1].startswith('Повторний'))

    async def test_429_retry_after_is_respected(self):
        self.sender.failures[1] = TelegramError(429,30)
        await self.send('КАБ на Суми')
        self.sender.failures.clear()
        await self.pipeline.dispatch(NOW+timedelta(seconds=29))
        self.assertEqual(self.delivered(),[])
        await self.pipeline.dispatch(NOW+timedelta(seconds=31))
        self.assertEqual(len(self.delivered()),1)

    async def test_intake_rollback_allows_retry(self):
        with patch.object(self.db,'notify',side_effect=RuntimeError('simulated disk error')):
            with self.assertRaises(RuntimeError):
                await self.send('КАБ на Суми',message_id=10)
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM source_messages').fetchone()[0],0)
        result = await self.send('КАБ на Суми',message_id=10)
        self.assertTrue(result.sent)

    async def test_each_repeat_from_same_source_creates_a_wave(self):
        for minute,text in enumerate(['КАБ на Суми','Повторний пуск КАБ на Суми','Ще КАБ на Суми']):
            self.assertTrue((await self.send(text,minute=minute)).sent)
        self.assertEqual(len(self.delivered()),3)

    async def test_repeat_confirmation_from_other_source_is_duplicate(self):
        await self.send('Повторний пуск КАБ на Суми')
        self.assertTrue((await self.send('Ще КАБ на Суми','b',minute=1)).duplicate)
        self.assertEqual(len(self.delivered()),1)

    async def test_repeat_from_other_source_outside_group_window_is_new(self):
        await self.send('Повторний пуск КАБ на Суми')
        self.assertTrue((await self.send('Ще КАБ на Суми','b',minute=2)).sent)

    async def test_old_key_cannot_suppress_new_launch_forever(self):
        await self.send('КАБ на Суми')
        await self.send('Загроза КАБ для Сум',minute=5)
        self.assertTrue((await self.send('КАБ на Суми',minute=11)).sent)

    async def test_contextual_fall_binds_to_source_not_latest_global_event(self):
        await self.send('КАБ на Суми','a')
        await self.send('КАБ на Хотінь','b',1)
        result = await self.send('Попередні впали','a',2)
        self.assertTrue(result.sent)
        self.assertIn('Суми',result.text)
        self.assertNotIn('Хотінь',result.text)

    async def test_unknown_source_ambiguous_fall_is_rejected(self):
        await self.send('КАБ на Суми','a')
        await self.send('КАБ на Хотінь','b',1)
        self.assertFalse((await self.send('Попередні впали','c',2)).sent)

    async def test_same_source_multiple_waves_context_is_not_guessed(self):
        await self.send('КАБ на Суми')
        await self.send('Повторний пуск КАБ на Суми',minute=1)
        self.assertFalse((await self.send('Попередні впали',minute=2)).sent)

    async def test_duplicate_fall_from_other_channel_is_not_sent(self):
        await self.send('КАБ на Суми')
        await self.send('КАБи впали в Сумах',minute=1)
        result = await self.send('КАБи впали в Сумах','b',2)
        self.assertTrue(result.duplicate)
        self.assertEqual(len(self.delivered()),2)

    async def test_repeated_contextual_fall_cannot_close_other_target(self):
        await self.send('КАБ на Суми','a')
        await self.send('КАБ на Хотінь','b',1)
        await self.send('Попередні впали','a',2)
        result = await self.send('Попередні впали','a',3)
        self.assertTrue(result.duplicate)
        self.assertEqual(len(self.delivered()),3)

    async def test_community_then_settlement_is_new_information(self):
        await self.send('КАБ на Юнаківську громаду')
        result = await self.send('КАБ курсом на Кияницю',minute=1)
        self.assertTrue(result.sent)
        self.assertIn('Кияниця',result.text)

    async def test_edit_adds_new_target_without_repeating_old_target(self):
        await self.send('КАБ на Суми',message_id=1)
        result = await self.send('КАБ на Суми та Хотінь',minute=1,message_id=1,edited=True)
        self.assertTrue(result.sent)
        self.assertIn('Хотінь',result.text)
        self.assertNotIn('Суми',result.text)
        self.assertEqual(len(self.delivered()),2)

    async def test_edit_of_repeat_does_not_create_another_wave(self):
        await self.send('Повторний пуск КАБ на Суми',message_id=1)
        result = await self.send('Повторний пуск КАБ на Суми!',minute=1,message_id=1,edited=True)
        self.assertTrue(result.duplicate)

    async def test_previous_fall_and_new_launch_both_survive(self):
        await self.send('КАБ на Суми')
        result = await self.send('КАБ на Суми. Попередні впали',minute=1)
        self.assertEqual(result.queued,2)
        self.assertEqual(len(self.delivered()),3)
        self.assertIn('впали',self.delivered()[1])
        self.assertTrue(self.delivered()[2].startswith('Пуск'))

    async def test_not_observed_does_not_claim_fall(self):
        result = await self.send('КАБи не фіксуються в Сумах')
        self.assertIn('не фіксуються',result.text)
        self.assertNotIn('впали',result.text)

    async def test_not_observed_then_actual_fall_is_separate_update(self):
        await self.send('КАБ на Суми')
        await self.send('КАБи не фіксуються в Сумах',minute=1)
        self.assertTrue((await self.send('КАБи впали в Сумах',minute=2)).sent)

    async def test_mixed_weapons_never_borrow_each_others_target(self):
        result = await self.send('КАБ на Глухів. Шахед на Суми')
        self.assertFalse(result.sent)

    async def test_aftermath_does_not_hide_fresh_launch_in_next_sentence(self):
        result = await self.send('Влучання КАБ у Сумах. Повторний пуск КАБ на Хотінь')
        self.assertTrue(result.sent)
        self.assertIn('Хотінь',result.text)
        self.assertNotIn('Суми',result.text)

    async def test_original_date_controls_edited_post_freshness(self):
        source = SourceMessage('a',1,'КАБ на Суми',NOW-timedelta(minutes=11),NOW,True)
        self.assertTrue((await self.pipeline.handle(source,NOW)).stale)

    async def test_decisions_include_rejection_and_queue(self):
        await self.send('Пусків КАБ на Суми немає')
        await self.send('КАБ на Суми')
        reasons = {r[0] for r in self.db.connection.execute('SELECT reason FROM decisions')}
        self.assertIn('negated',reasons)
        self.assertIn('queued',reasons)

    async def test_retention_removes_old_sources_decisions_and_deliveries(self):
        await self.send('КАБ на Суми')
        self.db.cleanup(NOW+timedelta(days=91))
        for table in ['source_messages','decisions','waves','wave_targets','observations','notifications','deliveries']:
            self.assertEqual(self.db.connection.execute('SELECT count(*) FROM '+table).fetchone()[0],0,table)

    async def test_source_texts_are_erased_after_a_few_hours_but_stay_deduplicated(self):
        await self.send('Пусків КАБ на Суми немає',message_id=10)
        await self.send('КАБ на Суми',message_id=11)
        self.assertEqual(self.db.cleanup(NOW+timedelta(hours=2)),0)
        self.assertGreater(self.db.cleanup(NOW+timedelta(hours=3,minutes=1)),0)
        conn = self.db.connection
        self.assertEqual(conn.execute("SELECT count(*) FROM source_messages WHERE text!=''").fetchone()[0],0)
        self.assertEqual(conn.execute("SELECT count(*) FROM decisions WHERE fragment!=''").fetchone()[0],0)
        self.assertEqual(conn.execute('SELECT count(*) FROM source_messages').fetchone()[0],2)
        self.assertEqual(conn.execute('PRAGMA secure_delete').fetchone()[0],1)
        sent = len(self.sender.messages)
        message = SourceMessage('a',11,'КАБ на Суми',NOW,NOW,False)
        self.assertFalse((await self.pipeline.handle(message,NOW+timedelta(minutes=1))).sent)
        self.assertEqual(len(self.sender.messages),sent)
        self.db.close()
        self.assertNotIn('Пусків КАБ'.encode(),self.path.read_bytes())
        self.db = Database(self.path)

    async def test_status_is_readable_and_contains_no_message_text(self):
        await self.send('КАБ на Суми')
        with self.db.connection:
            self.db.health('a',True,NOW)
        path = Path(self.temp.name)/'status.json'
        status = write_status(self.db,path,True)
        self.assertEqual(status['deliveries']['delivered'],3)
        self.assertNotIn('КАБ на Суми',path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777,0o600)


class ClassifierRegressionTests(unittest.TestCase):
    def test_negated_potential_and_historical_reports(self):
        for text in ['Пусків КАБ на Суми немає','Не було пусків КАБ на Суми','КАБ не летить на Суми',
                     'Загроза застосування КАБ на Суми','Можливі пуски КАБ на Суми',
                     'Вчора були пуски КАБ на Суми','Без повторних пусків КАБ на Суми']:
            with self.subTest(text=text):
                self.assertEqual(classify_all(text,NOW),())

    def test_actual_threat_does_not_become_launch(self):
        result = classify_all('Загроза КАБ для Сум',NOW)
        self.assertEqual(result[0].fact_type,FactType.THREAT)

    def test_longest_place_name_wins(self):
        for text,expected in [('Мала Корчаківка','Мала Корчаківка'),('Малу Корчаківку','Мала Корчаківка'),('Верхнє Піщане','Верхнє Піщане')]:
            self.assertEqual([x.canonical for x in find_locations(text)],[expected])

    def test_two_separate_overlapping_place_mentions_preserved(self):
        self.assertEqual({x.canonical for x in find_locations('Мала Корчаківка та Корчаківка')},{'Мала Корчаківка','Корчаківка'})

    def test_out_of_scope_post_blocks_bare_fall(self):
        for text in ['Есмань. Попередні впали','КАБ на Глухів\nПопередні впали','Шахед на Суми. Попередні впали']:
            self.assertEqual(classify_all(text,NOW),())


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_recovers_only_current_messages(self):
        class Message:
            def __init__(self,i,age):
                self.id=i;self.date=NOW-timedelta(minutes=age);self.message='КАБ на Суми';self.edit_date=None
        class Client:
            async def iter_messages(self,entity):
                for message in [Message(3,1),Message(2,5),Message(1,11)]:
                    yield message
        recovered = await recover_channel(Client(),None,'a',NOW-timedelta(minutes=10))
        self.assertEqual([m.message_id for m in recovered],[3,2])

    async def test_second_process_lock_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with ProcessLock(Path(td)/'reader.lock'):
                with self.assertRaises(RuntimeError):
                    with ProcessLock(Path(td)/'reader.lock'):
                        pass

    async def test_sender_attempts_all_recipients_on_one_failure(self):
        sender = BotApiSender('fake',[1,2,3])
        attempted=[]
        async def send(chat,text):
            attempted.append(chat)
            if chat==2:
                raise TelegramError(403)
        sender.send_to=send
        with self.assertRaises(TelegramError):
            await sender.send('test')
        self.assertEqual(attempted,[1,2,3])


class MigrationTests(unittest.TestCase):
    def test_legacy_upgrade_preserves_history_without_resending(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'legacy.db'
            now = datetime.now(UTC)
            at = now.isoformat()
            conn = sqlite3.connect(path)
            conn.executescript('''
                CREATE TABLE events(id INTEGER PRIMARY KEY, location_key TEXT,location_label TEXT,started_at TEXT,last_at TEXT,active INTEGER);
                CREATE TABLE facts(id INTEGER PRIMARY KEY,event_id INTEGER REFERENCES events(id),fact_key TEXT,fact_type TEXT,text TEXT,created_at TEXT);
            ''')
            conn.execute('INSERT INTO events VALUES(1,?,?,?,?,1)',('sumy:sumy','Суми',at,at))
            conn.execute('INSERT INTO facts VALUES(1,1,?,?,?,?)',('launch:sumy:sumy:0','launch','КАБ на Суми',at))
            conn.commit();conn.close()
            db = Database(path)
            self.assertEqual(db.connection.execute('SELECT count(*) FROM facts').fetchone()[0],1)
            self.assertEqual(db.connection.execute('SELECT count(*) FROM waves').fetchone()[0],1)
            self.assertEqual(db.connection.execute('SELECT count(*) FROM deliveries').fetchone()[0],0)
            sender = Sender()
            source = SourceMessage('b',2,'Пуск КАБ на Суми',now,now)
            result = asyncio.run(Pipeline(db,sender).handle(source,now))
            self.assertTrue(result.duplicate)
            self.assertEqual(sender.messages,[])
            db.close()
            db = Database(path)
            self.assertEqual(db.connection.execute('SELECT count(*) FROM waves').fetchone()[0],1)
            db.close()

    def test_legacy_retention_cleans_children_before_events(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'legacy.db'
            conn = sqlite3.connect(path)
            conn.executescript('''
                CREATE TABLE events(id INTEGER PRIMARY KEY, location_key TEXT,location_label TEXT,started_at TEXT,last_at TEXT,active INTEGER);
                CREATE TABLE facts(id INTEGER PRIMARY KEY,event_id INTEGER REFERENCES events(id),fact_key TEXT,fact_type TEXT,text TEXT,created_at TEXT);
            ''')
            at = (datetime.now(UTC)-timedelta(days=100)).isoformat()
            conn.execute('INSERT INTO events VALUES(1,?,?,?,?,0)',('sumy:sumy','Суми',at,at))
            conn.execute('INSERT INTO facts VALUES(1,1,?,?,?,?)',('launch:sumy:sumy:0','launch','КАБ на Суми',at))
            conn.commit();conn.close()
            db = Database(path)
            db.cleanup(datetime.now(UTC))
            self.assertEqual(db.connection.execute('SELECT count(*) FROM facts').fetchone()[0],0)
            self.assertEqual(db.connection.execute('SELECT count(*) FROM events').fetchone()[0],0)
            db.close()


class AdditionalSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_questions_unconfirmed_and_reversed_negation_are_not_launches(self):
        for text in ['КАБ на Суми?','Пуск КАБ на Суми не підтверджено',
                     'Не підтверджено пуск КАБ на Суми','Немає пусків КАБ на Суми',
                     'Загрози КАБ на Суми немає','Скасовано загрозу КАБ для Сум']:
            with self.subTest(text=text):
                self.assertEqual(classify_all(text,NOW),())

    async def test_bare_not_observed_update_keeps_its_meaning(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td)/'test.db')
            sender = Sender()
            pipeline = Pipeline(db,sender)
            await pipeline.handle(SourceMessage('a',1,'КАБ на Суми',NOW,NOW),NOW)
            at = NOW+timedelta(minutes=1)
            result = await pipeline.handle(SourceMessage('a',2,'КАБи не фіксуються',at,at),at)
            self.assertTrue(result.sent)
            self.assertNotIn('впали',result.text)
            db.close()

    async def test_future_dated_report_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td)/'test.db')
            sender = Sender()
            result = await Pipeline(db,sender).handle(SourceMessage('a',1,'КАБ на Суми',NOW+timedelta(hours=1),NOW),NOW)
            self.assertFalse(result.sent)
            self.assertEqual(sender.messages,[])
            db.close()

    async def test_sender_http_error_is_sanitized_and_retains_retry_after(self):
        import io
        import urllib.error
        sender = BotApiSender('secret-test-token',[1])
        error = urllib.error.HTTPError('https://example.invalid/secret-test-token',429,'error',{},
                                       io.BytesIO(b'{"parameters":{"retry_after":17}}'))
        with patch('urllib.request.urlopen',side_effect=error):
            with self.assertRaises(TelegramError) as context:
                sender._request_sync('sendMessage',{})
        self.assertEqual(context.exception.retry_after,17)
        self.assertNotIn('secret-test-token',str(context.exception))

    async def test_sender_rate_limit_prevents_second_http_request(self):
        sender = BotApiSender('fake',[1])
        with patch.object(sender,'_send_sync') as request:
            await sender.send_to(1,'one')
            with self.assertRaises(TelegramError):
                await sender.send_to(1,'two')
            self.assertEqual(request.call_count,1)

    async def test_removed_recipient_is_not_sent_queued_message(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td)/'test.db')
            sender = Sender()
            pipeline = Pipeline(db,sender,auto_dispatch=False)
            await pipeline.handle(SourceMessage('a',1,'КАБ на Суми',NOW,NOW),NOW)
            sender.chat_ids=(1,3)
            pipeline = Pipeline(db,sender)
            await pipeline.dispatch(NOW)
            self.assertEqual([x[0] for x in sender.messages],[1,3])
            db.close()
