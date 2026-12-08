import asyncio
import os
import sqlite3
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from kab_bot.config import Settings
from kab_bot.database import Database
from kab_bot.main import run, bot_updates_loop
from kab_bot.runtime import cleanup_artifacts
from kab_bot.pipeline import Pipeline

UTC = timezone.utc


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_recovers_history_reports_missing_source_and_stops_cleanly(self):
        now = datetime.now(UTC)
        clients=[]
        class Client:
            def __init__(self,*args,**kwargs):
                self.connected=False;self.handlers=[];clients.append(self)
            def add_event_handler(self,callback,event):
                self.handlers.append(callback)
            async def start(self,**kwargs):
                self.connected=True
            async def get_input_entity(self,channel):
                if channel=='@missing':
                    raise RuntimeError('not accessible')
                return -1001
            async def iter_messages(self,entity):
                yield types.SimpleNamespace(id=0,date=now,message='КАБ на Хотінь',edit_date=None)
                yield types.SimpleNamespace(id=1,date=now,message='КАБ на Суми',edit_date=None)
            def is_connected(self):
                return self.connected
            async def run_until_disconnected(self):
                await asyncio.sleep(0.03)
            async def disconnect(self):
                self.connected=False
        original_handle = Pipeline.handle
        async def fail_one(pipeline, message, *args, **kwargs):
            if message.message_id == 0:
                raise OSError('temporary failure')
            return await original_handle(pipeline, message, *args, **kwargs)
        sent=[]
        class Sender:
            def __init__(self,token,chat_ids):
                self.chat_ids=chat_ids
            async def configure_profile(self):
                pass
            async def send_to(self,chat_id,text,**kwargs):
                sent.append((chat_id,text))
            async def get_updates(self,offset):
                await asyncio.sleep(3600)
        telethon=types.SimpleNamespace(TelegramClient=Client,
            events=types.SimpleNamespace(NewMessage=lambda:None,MessageEdited=lambda:None),
            utils=types.SimpleNamespace(get_peer_id=lambda x:x))
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)
            settings=Settings(1,'fake','fake',(1,),'',path/'test.db',path/'session',('@ok','@missing'))
            with patch.dict('sys.modules',{'telethon':telethon}), patch('kab_bot.main.BotApiSender',Sender), \
                 patch('kab_bot.main.notify_owner',new_callable=AsyncMock) as notify,patch('kab_bot.main.secure_files'), patch('kab_bot.main.Pipeline.handle', fail_one):
                with self.assertRaises(ConnectionError):
                    await run(settings)
                notify.assert_awaited_once()
                self.assertIn('@missing',notify.call_args.args[-1])
            self.assertEqual(len(sent),1)
            self.assertIn('Суми',sent[0][1])
            self.assertFalse(clients[0].connected)
            conn=sqlite3.connect(path/'test.db')
            self.assertEqual(dict(conn.execute('SELECT channel,ok FROM source_health')),{'ok':1,'missing':0})
            self.assertEqual(conn.execute("SELECT count(*) FROM deliveries WHERE status='delivered'").fetchone()[0],1)
            conn.close()

    async def test_unknown_chat_is_recorded_but_cannot_read_admin_status(self):
        stop=asyncio.Event()
        sent=[]
        class Sender:
            chat_ids=(1,)
            async def get_updates(self,offset):
                stop.set()
                return [{'update_id':2,'message':{'chat':{'id':999,'type':'private'},'text':'/status'}}]
            async def send_to(self,*args,**kwargs):
                sent.append(args)
        with tempfile.TemporaryDirectory() as td:
            db=Database(Path(td)/'test.db')
            await bot_updates_loop(Sender(),stop,db,1)
            self.assertEqual(sent,[])
            self.assertEqual(db.get_meta('bot_offset'),'3')
            self.assertEqual(db.connection.execute('SELECT chat_id FROM bot_chats').fetchone()[0],999)
            db.close()

    async def test_old_logs_cleaned_without_touching_unrelated_files(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)
            old=datetime.now(UTC)-timedelta(days=91)
            for name in ['service.log.1','tg-kab.log','unrelated.log']:
                file=path/name;file.write_text('test')
                os.utime(file,(old.timestamp(),old.timestamp()))
            (path/'service.log').write_text('current')
            cleanup_artifacts(path,datetime.now(UTC))
            self.assertFalse((path/'service.log.1').exists())
            self.assertFalse((path/'tg-kab.log').exists())
            self.assertTrue((path/'unrelated.log').exists())
            self.assertTrue((path/'service.log').exists())
