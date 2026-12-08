import asyncio
import sqlite3
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from kab_bot.config import Settings
from kab_bot.database import Database
from kab_bot.main import delivery_worker, run
from kab_bot.models import SourceMessage
from kab_bot.pipeline import Pipeline
from kab_bot.sender import BotApiSender


UTC = timezone.utc


class SpeedTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / 'test.db')
        self.tasks = []
        self.stops = []

    async def asyncTearDown(self):
        for stop in self.stops:
            stop.set()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.db.close()
        self.temp.cleanup()

    async def report(self, pipeline, text, message_id=1, published=None, channel='a'):
        now = datetime.now(UTC)
        return await pipeline.handle(SourceMessage(channel, message_id, text, published or now, now), now)

    def start_workers(self, pipeline):
        stop = asyncio.Event()
        self.stops.append(stop)
        self.tasks.extend(asyncio.create_task(delivery_worker(pipeline, chat, stop)) for chat in pipeline.recipients)

    async def test_first_clear_message_wakes_idle_worker_without_confirmation(self):
        delivered = asyncio.Event()
        class Sender:
            chat_ids = (1,)
            async def send_to(self, chat, text):
                delivered.set()
        pipeline = Pipeline(self.db, Sender(), auto_dispatch=False)
        self.start_workers(pipeline)
        await asyncio.sleep(0)  # Worker is waiting on an empty queue.
        started = time.monotonic()
        result = await self.report(pipeline, 'Пуск КАБ на Суми')
        await asyncio.wait_for(delivered.wait(), 0.5)
        self.assertEqual(result.queued, 1)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM source_messages').fetchone()[0], 1)

    async def test_slow_recipient_does_not_block_other_recipient_or_next_launch(self):
        slow_started, release, first_fast, second_fast = (asyncio.Event() for _ in range(4))
        fast = []
        class Sender:
            chat_ids = (1, 2)
            async def send_to(self, chat, text):
                if chat == 1:
                    slow_started.set()
                    await release.wait()
                else:
                    fast.append(text)
                    (first_fast if len(fast) == 1 else second_fast).set()
        pipeline = Pipeline(self.db, Sender(), auto_dispatch=False)
        self.start_workers(pipeline)
        await self.report(pipeline, 'Пуск КАБ на Суми')
        await asyncio.wait_for(slow_started.wait(), 0.5)
        await asyncio.wait_for(first_fast.wait(), 0.5)
        await self.report(pipeline, 'Повторний пуск КАБ на Суми', 2)
        await asyncio.wait_for(second_fast.wait(), 0.5)
        self.assertFalse(release.is_set())
        self.assertTrue(fast[0].startswith('Пуск'))
        self.assertTrue(fast[1].startswith('Повторний'))
        release.set()

    async def test_concurrent_dispatches_do_not_send_same_delivery_twice(self):
        sent = []
        class Sender:
            chat_ids = (1,)
            async def send_to(self, chat, text):
                await asyncio.sleep(0)
                sent.append(text)
        pipeline = Pipeline(self.db, Sender(), auto_dispatch=False)
        await self.report(pipeline, 'Пуск КАБ на Суми')
        await asyncio.gather(pipeline.dispatch(), pipeline.dispatch_to(1), pipeline.dispatch())
        self.assertEqual(len(sent), 1)

    async def test_local_pacing_waits_exact_interval_without_fake_retry(self):
        sender = BotApiSender('fake', [1])
        sender._next_chat[1] = time.monotonic() + 0.04
        pipeline = Pipeline(self.db, sender, auto_dispatch=False)
        await self.report(pipeline, 'Пуск КАБ на Суми')
        started = time.monotonic()
        with patch.object(sender, '_send_sync') as request:
            await pipeline.dispatch()
            self.assertEqual(request.call_count, 1)
        self.assertLess(time.monotonic() - started, 0.5)
        row = self.db.connection.execute('SELECT status,attempts FROM deliveries').fetchone()
        self.assertEqual(tuple(row), ('delivered', 1))

    async def test_notification_expiring_during_rate_wait_never_starts_http(self):
        sender = BotApiSender('fake', [1])
        sender._next_chat[1] = time.monotonic() + 0.2
        pipeline = Pipeline(self.db, sender, max_age=timedelta(milliseconds=30), auto_dispatch=False)
        await self.report(pipeline, 'Пуск КАБ на Суми')
        with patch.object(sender, '_send_sync') as request:
            await pipeline.dispatch()
            request.assert_not_called()
        self.assertEqual(self.db.connection.execute('SELECT status FROM deliveries').fetchone()[0], 'expired')

    async def test_rate_wait_for_one_chat_does_not_hold_global_rate_lock(self):
        sender = BotApiSender('fake', [1, 2])
        sender._next_chat[1] = time.monotonic() + 0.08
        calls = []
        with patch.object(sender, '_send_sync', side_effect=lambda chat, *args: calls.append((chat, time.monotonic()))):
            expiry = datetime.now(UTC) + timedelta(seconds=1)
            await asyncio.gather(sender.send_notification(1, 'one', expiry), sender.send_notification(2, 'two', expiry))
        self.assertEqual([chat for chat, _ in calls], [2, 1])
        self.assertGreaterEqual(calls[1][1] - calls[0][1], 0.045)

    async def test_older_history_confirmation_does_not_duplicate_live_launch(self):
        class Sender:
            chat_ids = (1,)
            async def send_to(self, *args):
                pass
        pipeline = Pipeline(self.db, Sender(), auto_dispatch=False)
        await self.report(pipeline, 'Повторний пуск КАБ на Суми')
        older = datetime.now(UTC) - timedelta(seconds=2)
        result = await self.report(pipeline, 'Ще КАБ на Суми', 2, older, 'b')
        self.assertTrue(result.duplicate)
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM waves').fetchone()[0], 1)
        self.assertEqual(self.db.connection.execute('SELECT count(*) FROM notifications').fetchone()[0], 1)


class LiveRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_clear_live_alert_bypasses_initial_history_scan(self):
        delivered = asyncio.Event()
        class Client:
            def __init__(self, *args, **kwargs):
                self.handlers = []
                self.connected = False
            def add_event_handler(self, callback, event):
                self.handlers.append(callback)
            async def start(self, **kwargs):
                self.connected = True
            async def get_input_entity(self, channel):
                return -1001
            async def iter_messages(self, entity):
                event = types.SimpleNamespace(chat_id=-1001, message=types.SimpleNamespace(id=1, message='Пуск КАБ на Суми', date=datetime.now(UTC), edit_date=None))
                await self.handlers[0](event)
                # The history request is deliberately held until delivery.
                await asyncio.wait_for(delivered.wait(), 0.5)
                if False:
                    yield None
            def is_connected(self):
                return self.connected
            async def run_until_disconnected(self):
                await asyncio.sleep(0.01)
            async def disconnect(self):
                self.connected = False
        class Sender:
            def __init__(self, token, chats):
                self.chat_ids = chats
            async def configure_profile(self):
                pass
            async def send_to(self, *args, **kwargs):
                delivered.set()
            async def get_updates(self, offset):
                await asyncio.Event().wait()
        telethon = types.SimpleNamespace(TelegramClient=Client,
            events=types.SimpleNamespace(NewMessage=lambda: None, MessageEdited=lambda: None),
            utils=types.SimpleNamespace(get_peer_id=lambda value: value))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            settings = Settings(1, 'fake', 'fake', (1,), '', path/'test.db', path/'session', ('@ok',))
            with patch.dict('sys.modules', {'telethon': telethon}), patch('kab_bot.main.BotApiSender', Sender), \
                 patch('kab_bot.main.secure_files'), patch('kab_bot.main.clock.synchronize', new_callable=AsyncMock):
                with self.assertRaises(ConnectionError):
                    await asyncio.wait_for(run(settings), 2)
            self.assertTrue(delivered.is_set())
            with sqlite3.connect(path/'test.db') as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM deliveries WHERE status='delivered'").fetchone()[0], 1)

    async def test_live_alert_is_delivered_while_periodic_history_is_still_waiting(self):
        history_started, release_history, trigger_scan, delivered = (asyncio.Event() for _ in range(4))
        clients = []
        class Client:
            def __init__(self, *args, **kwargs):
                self.connected = False
                self.handlers = []
                self.scans = 0
                clients.append(self)
            def add_event_handler(self, callback, event):
                self.handlers.append(callback)
            async def start(self, **kwargs):
                self.connected = True
            async def get_input_entity(self, channel):
                return -1001
            async def iter_messages(self, entity):
                self.scans += 1
                if self.scans > 1:
                    history_started.set()
                    await release_history.wait()
                if False:
                    yield None
            def is_connected(self):
                return self.connected
            async def run_until_disconnected(self):
                trigger_scan.set()
                await history_started.wait()
                event = types.SimpleNamespace(chat_id=-1001, message=types.SimpleNamespace(id=1, message='Пуск КАБ на Суми', date=datetime.now(UTC), edit_date=None))
                await self.handlers[0](event)
                await asyncio.wait_for(delivered.wait(), 0.5)
                assert not release_history.is_set()
                release_history.set()
            async def disconnect(self):
                self.connected = False
        class Sender:
            def __init__(self, token, chats):
                self.chat_ids = chats
            async def configure_profile(self):
                pass
            async def send_to(self, chat, text, **kwargs):
                delivered.set()
            async def get_updates(self, offset):
                await asyncio.Event().wait()
        async def interval(stop, seconds):
            if seconds == 60:
                await trigger_scan.wait()
                trigger_scan.clear()
            else:
                try:
                    await asyncio.wait_for(stop.wait(), seconds)
                except asyncio.TimeoutError:
                    pass
        telethon = types.SimpleNamespace(TelegramClient=Client,
            events=types.SimpleNamespace(NewMessage=lambda: None, MessageEdited=lambda: None),
            utils=types.SimpleNamespace(get_peer_id=lambda value: value))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            settings = Settings(1, 'fake', 'fake', (1,), '', path/'test.db', path/'session', ('@ok',))
            with patch.dict('sys.modules', {'telethon': telethon}), patch('kab_bot.main.BotApiSender', Sender), \
                 patch('kab_bot.main.wait_interval', interval), patch('kab_bot.main.secure_files'), patch('kab_bot.main.clock.synchronize', new_callable=AsyncMock):
                with self.assertRaises(ConnectionError):
                    await asyncio.wait_for(run(settings), 2)
            self.assertTrue(delivered.is_set())
            self.assertFalse(clients[0].connected)
            with sqlite3.connect(path/'test.db') as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM deliveries WHERE status='delivered'").fetchone()[0], 1)
