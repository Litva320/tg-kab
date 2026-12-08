"""Replay saved sources into a temporary database; never contact Telegram.

Тексти дописів зберігаються лише кілька годин, тому відтворюється тільки свіжа історія.
"""
import argparse
import asyncio
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

from kab_bot.classifier import classify_all
from kab_bot.database import Database
from kab_bot.models import SourceMessage
from kab_bot.pipeline import Pipeline


class LocalOnly:
    chat_ids = ()

    async def send_to(self, *args):
        raise AssertionError('Offline replay must not send messages')


async def replay(path, examples):
    source = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    source.row_factory = sqlite3.Row
    try:
        rows = source.execute('SELECT * FROM source_messages ORDER BY received_at,id').fetchall()
        accepted = {row[0] for row in source.execute("SELECT DISTINCT text_hash FROM decisions WHERE reason='queued'")}
    finally:
        source.close()
    with tempfile.TemporaryDirectory(prefix='tg-kab-replay-') as directory:
        database = Database(Path(directory) / 'replay.db')
        try:
            pipeline = Pipeline(database, LocalOnly(), auto_dispatch=False)
            additional, processed, summaries = [], 0, 0
            for row in rows:
                published = datetime.fromisoformat(row['published_at'])
                text = row['text']
                if not text:
                    continue
                if not (any(word in text.lower() for word in ('каб', 'фаб', 'керован')) or classify_all(text, published)):
                    continue
                received = datetime.fromisoformat(row['received_at'])
                reply = row['reply_to_message_id'] if 'reply_to_message_id' in row.keys() else 0
                message = SourceMessage(row['channel'], row['message_id'], text, published, received, bool(row['edited']), reply)
                result = await pipeline.handle(message, received)
                processed += 1
                summaries += result.queued
                if result.queued and row['text_hash'] not in accepted:
                    additional.append((text, result.text))
            conn = database.connection
            print('Відтворено збережених дописів:', processed)
            print('Коротких зведень:', summaries)
            print('Семантичних фактів у тимчасовій базі:', conn.execute('SELECT count(*) FROM notifications').fetchone()[0])
            print('Раніше не прийнятих дописів:', len(additional))
            print('Зовнішніх доставок:', conn.execute('SELECT count(*) FROM deliveries').fetchone()[0])
            print('Цілісність бази:', conn.execute('PRAGMA integrity_check').fetchone()[0])
            print('Порушень зв’язків:', len(conn.execute('PRAGMA foreign_key_check').fetchall()))
            if examples:
                for original, notice in additional[-examples:]:
                    print('\nДопис:', original[:500].replace('\n', ' | '))
                    print(notice)
        finally:
            database.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=Path('data/tg_kab.sqlite3'))
    parser.add_argument('--examples', type=int, default=0)
    args = parser.parse_args()
    asyncio.run(replay(args.database, max(0, min(args.examples, 20))))
