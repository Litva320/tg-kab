from __future__ import annotations

from .clock import clock, utc_now

import asyncio
import fcntl
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import SourceMessage

UTC = timezone.utc


class ProcessLock:
    """Prevent two readers from opening the same Telegram session."""
    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+')
        self.path.chmod(0o600)
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.file.close()
            raise RuntimeError('Інший екземпляр TG-KAB вже працює') from None
        return self

    def __exit__(self, *args):
        self.file.close()


def secure_files(settings):
    paths = [Path('.env'), settings.db_path, Path(str(settings.session_path)+'.session')]
    paths.extend(settings.db_path.parent.glob(settings.db_path.name+'-*'))
    paths.extend(settings.session_path.parent.glob(settings.session_path.name+'.session-*'))
    for path in paths:
        if path.exists():
            path.chmod(0o600)


def cleanup_artifacts(directory, now, days=90):
    cutoff = (now - timedelta(days=days)).timestamp()
    directory = Path(directory)
    paths = list(directory.glob('service.log*')) + [directory/'tg-kab.log']
    paths += list((directory/'backups').glob('before-reliability-*.sqlite3'))
    paths += list((directory/'backups').glob('before-tracking-*.sqlite3'))
    for path in paths:
        if path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink()


async def recover_channel(client, entity, channel, cutoff):
    messages = []
    async for message in client.iter_messages(entity):
        if message.date < cutoff:
            break
        if message.message:
            messages.append(SourceMessage(channel,int(message.id),message.message,message.date,
                                          utc_now(),bool(message.edit_date),
                                          getattr(message, 'reply_to_msg_id', None) or 0))
    return messages


def write_status(database, path, connected):
    conn = database.connection
    payload = {
        'updated_at': utc_now().isoformat(), 'connected': connected,
        'timezone': 'Europe/Kyiv',
        'clock': {'synchronized_at': clock.synced_at.isoformat() if clock.synced_at else None,
                  'host_offset_seconds': clock.host_offset_seconds},
        'sources': [dict(x) for x in conn.execute('SELECT * FROM source_health ORDER BY channel')],
        'deliveries': {x[0]: x[1] for x in conn.execute('SELECT status,count(*) FROM deliveries GROUP BY status')},
        'recent_decisions': [dict(x) for x in conn.execute('SELECT id,reason,created_at FROM decisions ORDER BY id DESC LIMIT 20')],
    }
    path = Path(path)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(payload,ensure_ascii=False,indent=2))
    temp.chmod(0o600)
    temp.replace(path)
    return payload


async def wait_interval(stop_event, seconds):
    try:
        await asyncio.wait_for(stop_event.wait(),seconds)
    except asyncio.TimeoutError:
        pass
