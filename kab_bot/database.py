from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


UTC = timezone.utc
# Тексти дописів каналів потрібні лише для аналізу; після цього строку вони стираються.
TEXT_RETENTION_HOURS = 3


def stamp(value):
    return value.astimezone(UTC).isoformat()


class Database:
    """Single-process SQLite store. Intake and outbox creation commit together."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(self.path), timeout=10)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute('PRAGMA journal_mode=WAL')
        # Видалені тексти перезаписуються нулями, а не лишаються у вільних сторінках файлу.
        self.connection.execute('PRAGMA secure_delete=ON')
        self.connection.execute('PRAGMA foreign_keys=ON')
        self._create_schema()
        self.path.chmod(0o600)

    def _create_schema(self):
        self.connection.executescript('''
            CREATE TABLE IF NOT EXISTS source_messages (
                id INTEGER PRIMARY KEY, channel TEXT NOT NULL,
                message_id INTEGER NOT NULL, text_hash TEXT NOT NULL,
                text TEXT NOT NULL, published_at TEXT NOT NULL,
                received_at TEXT NOT NULL, edited INTEGER NOT NULL DEFAULT 0,
                reply_to_message_id INTEGER NOT NULL DEFAULT 0,
                UNIQUE(channel, message_id, text_hash)
            );
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS waves (
                id INTEGER PRIMARY KEY, kind TEXT NOT NULL, published_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wave_targets (
                wave_id INTEGER NOT NULL REFERENCES waves(id) ON DELETE CASCADE,
                location TEXT NOT NULL, label TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(wave_id, location)
            );
            CREATE TABLE IF NOT EXISTS observations (
                wave_id INTEGER NOT NULL REFERENCES waves(id) ON DELETE CASCADE,
                channel TEXT NOT NULL, message_id INTEGER NOT NULL,
                kind TEXT NOT NULL, published_at TEXT NOT NULL,
                PRIMARY KEY(wave_id, channel, message_id, kind)
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY, wave_id INTEGER NOT NULL REFERENCES waves(id) ON DELETE CASCADE,
                signature TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
                published_at TEXT NOT NULL, UNIQUE(wave_id, signature)
            );
            CREATE TABLE IF NOT EXISTS deliveries (
                id INTEGER PRIMARY KEY, notification_id INTEGER NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
                chat_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0, next_at TEXT NOT NULL,
                expires_at TEXT NOT NULL, delivered_at TEXT, error TEXT,
                UNIQUE(notification_id, chat_id)
            );
            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY, channel TEXT NOT NULL, message_id INTEGER NOT NULL,
                text_hash TEXT NOT NULL, fragment TEXT NOT NULL, reason TEXT NOT NULL,
                wave_id INTEGER, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS source_health (
                channel TEXT PRIMARY KEY, ok INTEGER NOT NULL,
                checked_at TEXT NOT NULL, last_message_at TEXT, error TEXT
            );
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY, notification_id INTEGER NOT NULL,
                note TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bot_chats (
                chat_id INTEGER PRIMARY KEY, chat_type TEXT NOT NULL, last_seen TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wave_details (
                wave_id INTEGER PRIMARY KEY REFERENCES waves(id) ON DELETE CASCADE,
                launch_number INTEGER NOT NULL DEFAULT 0,
                count INTEGER NOT NULL DEFAULT 0, count_max INTEGER NOT NULL DEFAULT 0,
                target_keys TEXT NOT NULL, target_labels TEXT NOT NULL,
                position_keys TEXT NOT NULL, position_labels TEXT NOT NULL,
                updated_at TEXT NOT NULL, position_relation TEXT NOT NULL DEFAULT '',
                stage TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS route_steps (
                id INTEGER PRIMARY KEY, wave_id INTEGER NOT NULL REFERENCES waves(id) ON DELETE CASCADE,
                role TEXT NOT NULL, location TEXT NOT NULL, label TEXT NOT NULL,
                published_at TEXT NOT NULL, UNIQUE(wave_id,role,location)
            );
            CREATE INDEX IF NOT EXISTS sources_received_idx ON source_messages(received_at);
            CREATE INDEX IF NOT EXISTS waves_time_idx ON waves(published_at);
            CREATE INDEX IF NOT EXISTS delivery_due_idx ON deliveries(status,next_at);
            CREATE INDEX IF NOT EXISTS decisions_time_idx ON decisions(created_at);
        ''')
        columns = {row['name'] for row in self.connection.execute('PRAGMA table_info(source_messages)')}
        if 'reply_to_message_id' not in columns:
            self.connection.execute('ALTER TABLE source_messages ADD COLUMN reply_to_message_id INTEGER NOT NULL DEFAULT 0')
        columns = {row['name'] for row in self.connection.execute('PRAGMA table_info(wave_details)')}
        if 'position_relation' not in columns:
            self.connection.execute("ALTER TABLE wave_details ADD COLUMN position_relation TEXT NOT NULL DEFAULT ''")
        if 'stage' not in columns:
            self.connection.execute("ALTER TABLE wave_details ADD COLUMN stage TEXT NOT NULL DEFAULT ''")
        self.connection.commit()
        with self.connection:
            if self.get_meta('schema_version') is None:
                self._import_legacy()
                self.set_meta('schema_version', '2')
            self.set_meta('schema_version', '4')

    def get_meta(self, key):
        row = self.connection.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key, value):
        self.connection.execute('INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key,str(value)))

    def _import_legacy(self):
        """Preserve recent deduplication context without resending old facts.

        Legacy source messages and tables stay intact until retention cleanup.
        No legacy fact is claimed to have reached a particular recipient.
        """
        tables = {r[0] for r in self.connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'facts', 'events'} <= tables:
            return
        cutoff = stamp(datetime.now(UTC) - timedelta(minutes=10))
        for event in self.connection.execute('SELECT * FROM events WHERE last_at>=?', (cutoff,)).fetchall():
            facts = self.connection.execute('SELECT * FROM facts WHERE event_id=? ORDER BY created_at,id', (event['id'],)).fetchall()
            if not facts:
                continue
            wave_id = self.new_wave(facts[0]['fact_type'], datetime.fromisoformat(facts[0]['created_at']))
            for fact in facts:
                source = self.connection.execute('SELECT * FROM source_messages WHERE text=? ORDER BY received_at DESC LIMIT 1', (fact['text'],)).fetchone()
                if source:
                    self.observe(wave_id, source['channel'], source['message_id'], fact['fact_type'], source['published_at'])
                parts = fact['fact_key'].split(':')
                key = event['location_key']
                if len(parts) >= 3:
                    key = 'hromada:' + parts[1] if parts[2] == '*' else ':'.join(parts[1:3])
                from .locations import LOCATIONS, HROMADA_LABELS
                labels = {x.key: x.canonical for x in LOCATIONS}
                labels.update({'hromada:' + k: v for k,v in HROMADA_LABELS.items()})
                self.add_target(wave_id, key, labels.get(key,event['location_label']), event['active'])
                self.connection.execute('INSERT OR IGNORE INTO notifications(wave_id,signature,kind,text,published_at) VALUES (?,?,?,?,?)',
                    (wave_id, 'legacy:' + str(fact['id']), fact['fact_type'], fact['text'], fact['created_at']))

    def save_source(self, message, now):
        text_hash = hashlib.sha256(message.text.encode()).hexdigest()
        cursor = self.connection.execute('''INSERT OR IGNORE INTO source_messages
            (channel,message_id,text_hash,text,published_at,received_at,edited,reply_to_message_id) VALUES (?,?,?,?,?,?,?,?)''',
            (message.channel,message.message_id,text_hash,message.text,stamp(message.published_at),stamp(now),int(message.edited),message.reply_to_message_id))
        if cursor.rowcount == 0:
            # Older versions persisted clock-rejected messages as consumed.
            # Retry only reports with no previous filtering/queue decision.
            retry = self.connection.execute("""SELECT 1 FROM decisions
                WHERE channel=? AND message_id=? AND text_hash=? AND reason='future_timestamp'
                AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.channel=? AND d.message_id=?
                    AND d.text_hash=? AND d.reason!='future_timestamp') LIMIT 1""",
                (message.channel,message.message_id,text_hash)*2).fetchone()
            return bool(retry), text_hash
        return True, text_hash

    def decision(self, message, text_hash, fragment, reason, now, wave_id=None):
        self.connection.execute('INSERT INTO decisions(channel,message_id,text_hash,fragment,reason,wave_id,created_at) VALUES (?,?,?,?,?,?,?)',
                                (message.channel,message.message_id,text_hash,fragment,reason,wave_id,stamp(now)))

    def recent_waves(self, at, max_age, active=True):
        rows = self.connection.execute('SELECT * FROM waves WHERE published_at>=? AND published_at<=? ORDER BY published_at DESC,id DESC',
                                       (stamp(at-max_age),stamp(at))).fetchall()
        result = []
        for row in rows:
            targets = self.connection.execute('SELECT * FROM wave_targets WHERE wave_id=?' + (' AND active=1' if active else ''), (row['id'],)).fetchall()
            if targets:
                result.append((row, targets))
        return result

    def new_wave(self, kind, at):
        return self.connection.execute('INSERT INTO waves(kind,published_at) VALUES (?,?)', (kind,stamp(at))).lastrowid

    def add_target(self, wave_id, location, label, active=True):
        self.connection.execute('INSERT OR IGNORE INTO wave_targets VALUES (?,?,?,?)', (wave_id,location,label,int(active)))

    def observe(self, wave_id, channel, message_id, kind, published_at):
        self.connection.execute('INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?)', (wave_id,channel,message_id,kind,published_at))

    def source_observations(self, wave_id, channel):
        return self.connection.execute('SELECT * FROM observations WHERE wave_id=? AND channel=?', (wave_id,channel)).fetchall()

    def details(self, wave_id):
        row = self.connection.execute('SELECT * FROM wave_details WHERE wave_id=?', (wave_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        for key in ('target_keys', 'target_labels', 'position_keys', 'position_labels'):
            result[key] = tuple(json.loads(result[key]))
        return result

    def save_details(self, wave_id, detail):
        values = [wave_id, detail['launch_number'], detail['count'], detail['count_max']]
        values += [json.dumps(detail[key], ensure_ascii=False) for key in ('target_keys', 'target_labels', 'position_keys', 'position_labels')]
        values.append(detail['updated_at'])
        values.append(detail.get('position_relation', ''))
        values.append(detail.get('stage', ''))
        self.connection.execute('''INSERT INTO wave_details VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(wave_id) DO UPDATE SET launch_number=excluded.launch_number,
            count=excluded.count,count_max=excluded.count_max,target_keys=excluded.target_keys,
            target_labels=excluded.target_labels,position_keys=excluded.position_keys,
            position_labels=excluded.position_labels,updated_at=excluded.updated_at,
            position_relation=excluded.position_relation,stage=excluded.stage''', values)

    def add_route_step(self, wave_id, role, keys, labels, at):
        for key, label in zip(keys, labels):
            self.connection.execute('INSERT OR IGNORE INTO route_steps(wave_id,role,location,label,published_at) VALUES (?,?,?,?,?)',
                                    (wave_id, role, key, label, stamp(at)))

    def route(self, wave_id, role):
        return self.connection.execute('SELECT * FROM route_steps WHERE wave_id=? AND role=? ORDER BY published_at,id', (wave_id,role)).fetchall()

    def notify(self, wave_id, candidate, text, recipients, max_age):
        signature = json.dumps([candidate.fact_type.value, sorted(candidate.locations), candidate.count,
                                candidate.count_max, candidate.position_locations, candidate.launch_number,
                                candidate.target_explicit, candidate.position_relation, candidate.stage], ensure_ascii=False)
        cursor = self.connection.execute('INSERT OR IGNORE INTO notifications(wave_id,signature,kind,text,published_at) VALUES (?,?,?,?,?)',
                                        (wave_id,signature,candidate.fact_type.value,text,stamp(candidate.published_at)))
        if not cursor.rowcount:
            return None
        notification_id = cursor.lastrowid
        for chat_id in recipients:
            self.connection.execute('INSERT INTO deliveries(notification_id,chat_id,next_at,expires_at) VALUES (?,?,?,?)',
                (notification_id,chat_id,stamp(candidate.published_at),stamp(candidate.published_at+max_age)))
        return notification_id

    def close_targets(self, wave_id, locations):
        for key in locations:
            self.connection.execute('UPDATE wave_targets SET active=0 WHERE wave_id=? AND location=?', (wave_id,key))

    def due_deliveries(self, now, chat_id=None):
        with self.connection:
            self.connection.execute("UPDATE deliveries SET status='expired',error='expired' WHERE status='pending' AND expires_at<?", (stamp(now),))
        # Preserve per-recipient chronology even when an earlier request is retrying.
        chat_filter = '' if chat_id is None else ' AND d.chat_id=?'
        values = (stamp(now),) if chat_id is None else (stamp(now),chat_id)
        return self.connection.execute('''SELECT d.*, n.text FROM deliveries d JOIN notifications n ON n.id=d.notification_id
            WHERE d.status='pending' AND d.next_at<=? AND NOT EXISTS (
                SELECT 1 FROM deliveries earlier WHERE earlier.chat_id=d.chat_id AND earlier.status='pending' AND earlier.id<d.id)
            ''' + chat_filter + ' ORDER BY d.id', values).fetchall()

    def next_delivery_at(self, chat_id):
        row = self.connection.execute("SELECT next_at,expires_at FROM deliveries WHERE chat_id=? AND status='pending' ORDER BY id LIMIT 1", (chat_id,)).fetchone()
        return min(datetime.fromisoformat(row['next_at']), datetime.fromisoformat(row['expires_at'])) if row else None

    def expire_delivery(self, delivery_id):
        with self.connection:
            self.connection.execute("UPDATE deliveries SET status='expired',error='expired' WHERE id=? AND status='pending'", (delivery_id,))

    def reject_removed_recipients(self, recipients):
        placeholders = ','.join('?' for _ in recipients) or 'NULL'
        with self.connection:
            self.connection.execute("UPDATE deliveries SET status='failed',error='recipient_removed' WHERE status='pending' AND chat_id NOT IN (" + placeholders + ')', recipients)

    def delivery_result(self, delivery_id, now, error=None, permanent=False, retry_after=0):
        with self.connection:
            if error is None:
                self.connection.execute("UPDATE deliveries SET status='delivered',delivered_at=?,attempts=attempts+1,error=NULL WHERE id=?", (stamp(now),delivery_id))
            else:
                row = self.connection.execute('SELECT attempts FROM deliveries WHERE id=?', (delivery_id,)).fetchone()
                delay = max(retry_after, min(60, 2 ** min(row[0]+1,6)))
                self.connection.execute('UPDATE deliveries SET status=?,attempts=attempts+1,next_at=?,error=? WHERE id=?',
                    ('failed' if permanent else 'pending', stamp(now+timedelta(seconds=delay)),error,delivery_id))

    def health(self, channel, ok, now, error=None, last_message=None):
        self.connection.execute('''INSERT INTO source_health VALUES (?,?,?,?,?) ON CONFLICT(channel) DO UPDATE SET
            ok=excluded.ok, checked_at=excluded.checked_at, error=excluded.error,
            last_message_at=COALESCE(excluded.last_message_at,source_health.last_message_at)''',
            (channel,int(ok),stamp(now),stamp(last_message) if last_message else None,error))

    def cleanup(self, now, days=90, text_hours=TEXT_RETENTION_HOURS):
        cutoff = stamp(now-timedelta(days=days))
        text_cutoff = stamp(now-timedelta(hours=text_hours))
        with self.connection:
            # Хеш, час і причина рішення лишаються для дедуплікації та статистики,
            # а сам текст допису й процитовані фрагменти стираються.
            erased = self.connection.execute("UPDATE source_messages SET text='' WHERE received_at<? AND text!=''", (text_cutoff,)).rowcount
            erased += self.connection.execute("UPDATE decisions SET fragment='' WHERE created_at<? AND fragment!=''", (text_cutoff,)).rowcount
            self.connection.execute('DELETE FROM source_messages WHERE received_at<?', (cutoff,))
            self.connection.execute('DELETE FROM decisions WHERE created_at<?', (cutoff,))
            self.connection.execute('DELETE FROM feedback WHERE created_at<?', (cutoff,))
            self.connection.execute('DELETE FROM bot_chats WHERE last_seen<?', (cutoff,))
            self.connection.execute('DELETE FROM waves WHERE published_at<?', (cutoff,))
            tables = {r[0] for r in self.connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if {'facts','events'} <= tables:
                self.connection.execute('DELETE FROM facts WHERE created_at<?', (cutoff,))
                self.connection.execute('DELETE FROM events WHERE last_at<? AND id NOT IN (SELECT event_id FROM facts)', (cutoff,))
        if erased:
            # Старі версії сторінок у WAL-журналі теж містять текст — переносимо й обрізаємо журнал.
            self.connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        return erased

    def close(self):
        self.connection.close()
