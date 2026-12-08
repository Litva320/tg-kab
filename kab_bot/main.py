from __future__ import annotations

from .clock import KyivFormatter, clock, utc_now

import asyncio
import logging
import os
import signal
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import Settings
from .classifier import analyze, TERMINAL_TYPES
from .database import Database
from .models import SourceMessage
from .pipeline import Pipeline
from .runtime import ProcessLock, cleanup_artifacts, recover_channel, secure_files, wait_interval, write_status
from .sender import BotApiSender
from .texts import WELCOME_TEXT

LOG = logging.getLogger('tg_kab')
UTC = timezone.utc


def status_text(database):
    rows = database.connection.execute('SELECT channel,ok FROM source_health ORDER BY channel').fetchall()
    pending = database.connection.execute("SELECT count(*) FROM deliveries WHERE status='pending'").fetchone()[0]
    failed = database.connection.execute("SELECT count(*) FROM deliveries WHERE status IN ('failed','expired')").fetchone()[0]
    return 'Стан TG-KAB\n' + '\n'.join(('%s: %s' % (x['channel'],'доступний' if x['ok'] else 'недоступний')) for x in rows) + '\nУ черзі: %s\nНедоставлені/застарілі: %s' % (pending,failed)


async def bot_updates_loop(sender, stop_event, database, admin_chat_id=0):
    saved = database.get_meta('bot_offset')
    offset = int(saved) if saved else None
    while not stop_event.is_set():
        try:
            updates = await sender.get_updates(offset)
            for update in updates:
                message = update.get('message') or {}
                chat_id = (message.get('chat') or {}).get('id')
                if isinstance(chat_id,int):
                    with database.connection:
                        database.connection.execute('INSERT INTO bot_chats VALUES (?,?,?) ON CONFLICT(chat_id) DO UPDATE SET last_seen=excluded.last_seen,chat_type=excluded.chat_type',
                            (chat_id,str(message['chat'].get('type','')),utc_now().isoformat()))
                command_text = str(message.get('text') or '').strip()
                reply = None
                if chat_id in sender.chat_ids and command_text:
                    parts = command_text.split(maxsplit=2)
                    command = parts[0].split('@',1)[0]
                    if command in ('/start','/help'):
                        reply = WELCOME_TEXT
                    elif chat_id == admin_chat_id and command == '/status':
                        reply = status_text(database)
                    elif chat_id == admin_chat_id and command == '/wrong':
                        if len(parts) >= 2 and parts[1].isdigit() and database.connection.execute('SELECT 1 FROM notifications WHERE id=?',(int(parts[1]),)).fetchone():
                            with database.connection:
                                database.connection.execute('INSERT INTO feedback(notification_id,note,created_at) VALUES (?,?,?)',
                                    (int(parts[1]),parts[2] if len(parts)>2 else 'Помилка',utc_now().isoformat()))
                            reply = 'Помилку збережено для перевірки.'
                        else:
                            reply = 'Формат: /wrong номер_сповіщення опис'
                if reply:
                    try:
                        await sender.send_to(chat_id,reply,parse_mode='HTML' if reply == WELCOME_TEXT else None)
                    except Exception as error:
                        LOG.warning('Не вдалося відповісти на команду: %s',type(error).__name__)
                if isinstance(update.get('update_id'),int):
                    offset = update['update_id']+1
                    with database.connection:
                        database.set_meta('bot_offset',offset)
        except Exception as error:
            LOG.warning('Помилка отримання команд: %s',type(error).__name__)
            await wait_interval(stop_event,5)


async def notify_owner(sender, admin_chat_id, text):
    if admin_chat_id:
        await sender.send_to(admin_chat_id,text)
    else:
        # The owner is the local Mac user. Never guess a recipient from friends.
        escaped = text.replace('\\','\\\\').replace('"','\\"').replace('\n',' ')
        process = await asyncio.create_subprocess_exec('/usr/bin/osascript','-e',
            'display notification "%s" with title "TG-KAB"' % escaped,
            stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(process.wait(),10)
        if process.returncode:
            raise RuntimeError('LocalNotificationFailed')


async def delivery_worker(pipeline, chat_id, stop_event):
    wake = pipeline.delivery_events[chat_id]
    while not stop_event.is_set():
        # Clear before draining: intake during a network request sets the event
        # again, so no new notification can be lost between dispatch and wait.
        wake.clear()
        try:
            await pipeline.dispatch_to(chat_id)
        except Exception as error:
            LOG.error('Черга доставки збережена; повтор: %s',type(error).__name__)
            await wait_interval(stop_event,1)
            continue
        next_at = pipeline.database.next_delivery_at(chat_id)
        delay = min(30, max(0.001, (next_at - utc_now()).total_seconds())) if next_at else 30
        try:
            await asyncio.wait_for(wake.wait(),delay)
        except asyncio.TimeoutError:
            pass


async def run(settings):
    from telethon import TelegramClient, events
    settings.session_path.parent.mkdir(parents=True, exist_ok=True)
    database = Database(settings.db_path)
    sender = BotApiSender(settings.bot_token,settings.allowed_chat_ids)
    pipeline = Pipeline(database,sender,auto_dispatch=False)
    client = TelegramClient(str(settings.session_path),settings.api_id,settings.api_hash,
                            sequential_updates=True)
    stop_event = asyncio.Event()
    tasks = []
    entities, channel_ids = {}, {}
    buffer = []
    recovering = True
    status_path = settings.db_path.parent/'status.json'
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT,signal.SIGTERM):
        loop.add_signal_handler(sig,stop_event.set)

    async def live_event(event):
        channel = channel_ids.get(event.chat_id)
        if not channel or not event.message.message:
            return
        message = event.message
        source = SourceMessage(channel,int(message.id),message.message,message.date,utc_now(),bool(message.edit_date),
                               getattr(message, 'reply_to_msg_id', None) or 0)
        if recovering:
            candidates, _ = analyze(source.text,source.published_at)
            clear = bool(candidates) and all(c.has_kab_term and c.locations and c.fact_type not in TERMINAL_TYPES for c in candidates)
            if not clear:
                # Only context-dependent startup updates need restored history.
                # A clear current KAB report is dispatched immediately.
                buffer.append(source)
                return
        try:
            await pipeline.handle(source)
            with database.connection:
                database.health(channel,True,utc_now(),last_message=message.date)
        except Exception as error:
            LOG.error('Помилка обробки; повтор з історії: %s',type(error).__name__)

    client.add_event_handler(live_event,events.NewMessage())
    client.add_event_handler(live_event,events.MessageEdited())

    async def handle_recovered(message):
        try:
            await pipeline.handle(message)
        except Exception as error:
            LOG.error('Помилка обробки історії; повтор при наступній перевірці: %s',type(error).__name__)

    async def reconcile():
        nonlocal recovering
        recovered = []
        failures = []
        async def read_channel(channel, cutoff):
            entity = entities.get(channel)
            if entity is None:
                entity = await client.get_input_entity(channel)
                from telethon import utils
                entities[channel] = entity
                channel_ids[utils.get_peer_id(entity)] = channel.lstrip('@')
            return await recover_channel(client,entity,channel.lstrip('@'),cutoff)

        async def read_bounded(channel, cutoff):
            try:
                messages = await asyncio.wait_for(read_channel(channel,cutoff),12)
                with database.connection:
                    database.health(channel.lstrip('@'),True,utc_now(),
                                    last_message=max((m.published_at for m in messages),default=None))
                return messages
            except Exception as error:
                failures.append(channel)
                entities.pop(channel,None)
                with database.connection:
                    database.health(channel.lstrip('@'),False,utc_now(),type(error).__name__)
                LOG.warning('Джерело %s недоступне: %s',channel,type(error).__name__)
                return []

        try:
            cutoff = utc_now()-pipeline.max_age
            for messages in await asyncio.gather(*(read_bounded(channel,cutoff) for channel in settings.channels)):
                recovered.extend(messages)
            # handle() has no network awaits in this mode. Merge buffered live
            # updates with history before applying chronological event logic.
            recovered.extend(buffer)
            buffer.clear()
            recovered.sort(key=lambda m:(m.published_at,m.message_id,m.edited))
            for message in recovered:
                await handle_recovered(message)
        finally:
            recovering = False
            # Also drain live events if history handling raised unexpectedly.
            pending = list(buffer)
            buffer.clear()
            for message in sorted(pending,key=lambda m:(m.published_at,m.message_id)):
                await handle_recovered(message)
        state = ','.join(sorted(failures))
        previous = database.get_meta('reported_source_failures')
        if state != (previous or ''):
            text = ('Недоступні джерела: '+state) if state else 'Доступ до всіх джерел відновлено.'
            try:
                await notify_owner(sender,settings.admin_chat_id,text)
            except Exception as error:
                LOG.warning('Не вдалося сповістити власника: %s',type(error).__name__)
            else:
                with database.connection:
                    database.set_meta('reported_source_failures',state)
        write_status(database,status_path,client.is_connected())
        LOG.info('Перевірено джерела: %s/%s; прочитано актуальних повідомлень: %s',len(settings.channels)-len(failures),len(settings.channels),len(recovered))

    async def source_loop():
        while not stop_event.is_set():
            await wait_interval(stop_event,60)
            if not stop_event.is_set():
                try:
                    await reconcile()
                    database.cleanup(utc_now())
                    cleanup_artifacts(settings.db_path.parent,utc_now())
                    secure_files(settings)
                except Exception as error:
                    LOG.error('Перевірка джерел буде повторена: %s',type(error).__name__)
                    await wait_interval(stop_event,5)

    async def clock_loop():
        while not stop_event.is_set():
            await wait_interval(stop_event,60)
            if not stop_event.is_set():
                try:
                    await clock.synchronize()
                except Exception as error:
                    LOG.warning('Синхронізація часу недоступна; використовуємо перевірений час: %s',type(error).__name__)

    async def status_loop():
        while not stop_event.is_set():
            write_status(database,status_path,client.is_connected())
            await wait_interval(stop_event,1)

    try:
        phone = settings.reader_phone or (lambda: input('Введіть номер Telegram у форматі +380...: ').strip())
        await client.start(phone=phone)
        secure_files(settings)
        database.cleanup(utc_now())
        # Restore pending deliveries immediately, without waiting for history
        # scans or nonessential profile requests to complete.
        tasks = [asyncio.create_task(delivery_worker(pipeline,chat_id,stop_event)) for chat_id in pipeline.recipients]
        await reconcile()
        try:
            await sender.configure_profile()
        except Exception as error:
            LOG.warning('Не вдалося оновити опис бота: %s',type(error).__name__)
        tasks += [asyncio.create_task(clock_loop()),asyncio.create_task(status_loop()),asyncio.create_task(source_loop()),
                 asyncio.create_task(bot_updates_loop(sender,stop_event,database,settings.admin_chat_id)),
                 asyncio.create_task(client.run_until_disconnected()),asyncio.create_task(stop_event.wait())]
        LOG.info('TG-KAB v4 запущено: короткі зведення, негайна доставка. Каналів налаштовано: %s',len(settings.channels))
        done,_ = await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if not task.cancelled() and task.exception():
                raise task.exception()
        if not stop_event.is_set():
            raise ConnectionError('ReaderDisconnected')
    finally:
        stop_event.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        await client.disconnect()
        write_status(database,status_path,False)
        database.close()
        for sig in (signal.SIGINT,signal.SIGTERM):
            loop.remove_signal_handler(sig)


async def supervise(settings):
    delay = 2
    while True:
        try:
            # Never clean up, reject or expire reports using unverified host time.
            await clock.synchronize()
            LOG.info('Час Telegram перевірено; різниця з Mac: %.1f с',clock.host_offset_seconds)
            await run(settings)
            return
        except Exception as error:
            LOG.error('Збій TG-KAB; відновлення через %s с: %s',delay,type(error).__name__)
            await asyncio.sleep(delay)
            delay = min(30,delay*2)


def main():
    os.umask(0o077)
    try:
        settings = Settings.from_env(Path('.env'))
        settings.db_path.parent.mkdir(parents=True,exist_ok=True)
        handler = RotatingFileHandler(settings.db_path.parent/'service.log',maxBytes=2_000_000,backupCount=5,encoding='utf-8')
        handler.setFormatter(KyivFormatter('%(asctime)s %(levelname)s %(name)s: %(message)s'))
        logging.basicConfig(level=logging.INFO,handlers=[handler])
        with ProcessLock(Path(str(settings.session_path)+'.lock')):
            secure_files(settings)
            asyncio.run(supervise(settings))
    except KeyboardInterrupt:
        pass
    except Exception as error:
        LOG.error('TG-KAB завершився з помилкою: %s',type(error).__name__)
        raise SystemExit(1)
