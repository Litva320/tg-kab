import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from kab_bot.clock import KyivFormatter, ReliableClock
from kab_bot.database import Database
from kab_bot.main import delivery_worker, supervise
from kab_bot.models import SourceMessage
from kab_bot.pipeline import Pipeline

UTC = timezone.utc
NOW = datetime(2026, 10, 9, 12, tzinfo=UTC)


class Sender:
    chat_ids = (1,)
    def __init__(self):
        self.sent = []
    async def send_to(self, chat_id, text):
        self.sent.append(text)


class ClockRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_verified_time_uses_elapsed_time_instead_of_host_clock(self):
        clock = ReliableClock()
        clock.anchor, clock.monotonic_at = NOW, 100
        with patch('kab_bot.clock.elapsed_time', return_value=115):
            self.assertEqual(clock.now(), NOW + timedelta(seconds=15))

    def test_log_time_uses_kyiv_and_verified_clock(self):
        with patch('kab_bot.clock.utc_now', return_value=NOW):
            self.assertEqual(KyivFormatter().formatTime(None), '2026-10-09 15:00:00.000+03:00')

    def test_sync_failure_preserves_verified_anchor(self):
        clock = ReliableClock()
        clock.anchor, clock.monotonic_at = NOW, 100
        with patch('kab_bot.clock.urllib.request.urlopen', side_effect=OSError):
            with self.assertRaises(OSError):
                clock.sync()
        self.assertEqual(clock.anchor, NOW)

    async def test_future_rejection_can_be_replayed_once_after_clock_recovers(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / 'db')
            sender = Sender()
            pipeline = Pipeline(db, sender)
            message = SourceMessage('a', 1, 'Пуск КАБ на Суми', NOW, NOW)
            await pipeline.handle(message, NOW-timedelta(hours=5))
            self.assertEqual(sender.sent, [])
            self.assertEqual(db.connection.execute('SELECT count(*) FROM source_messages').fetchone()[0], 0)
            self.assertTrue((await pipeline.handle(message, NOW)).sent)
            await pipeline.handle(message, NOW)
            self.assertEqual(len(sender.sent), 1)
            db.close()

    async def test_legacy_clock_rejection_does_not_poison_deduplication(self):
        with tempfile.TemporaryDirectory() as td:
            db = Database(Path(td) / 'db')
            sender = Sender()
            message = SourceMessage('a', 1, 'Пуск КАБ на Суми', NOW, NOW)
            with db.connection:
                _, digest = db.save_source(message, NOW-timedelta(hours=5))
                db.decision(message, digest, message.text, 'future_timestamp', NOW-timedelta(hours=5))
            pipeline = Pipeline(db, sender)
            self.assertTrue((await pipeline.handle(message, NOW)).sent)
            await pipeline.handle(message, NOW)
            self.assertEqual(len(sender.sent), 1)
            db.close()

    async def test_reader_failure_restarts_after_fresh_clock_check(self):
        with patch('kab_bot.main.clock.synchronize', new_callable=AsyncMock) as sync, \
             patch('kab_bot.main.run', new_callable=AsyncMock, side_effect=[ConnectionError(), None]) as run, \
             patch('kab_bot.main.clock.host_offset_seconds', 0), \
             patch('kab_bot.main.asyncio.sleep', new_callable=AsyncMock):
            await supervise(object())
            self.assertEqual(run.await_count, 2)
            self.assertEqual(sync.await_count, 2)

    async def test_delivery_worker_survives_transient_queue_failure(self):
        stop = asyncio.Event()
        class Queue:
            delivery_events = {1: asyncio.Event()}
            database = None
            calls = 0
            async def dispatch_to(self, chat_id):
                self.calls += 1
                if self.calls == 1:
                    raise OSError()
                stop.set()
            def next_delivery_at(self, chat_id):
                return None
        queue = Queue()
        queue.database = queue
        async def wait(*args):
            pass
        with patch('kab_bot.main.wait_interval', side_effect=wait):
            task = asyncio.create_task(delivery_worker(queue, 1, stop))
            # Dispatch sets stop; wake its final wait too.
            async def wake():
                while not stop.is_set():
                    await asyncio.sleep(0)
                queue.delivery_events[1].set()
            await asyncio.wait_for(asyncio.gather(task, wake()), 1)
        self.assertEqual(queue.calls, 2)
