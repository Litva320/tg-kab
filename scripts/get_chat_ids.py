"""Показати ID чатів, записаних працюючим ботом. Не конкурує за getUpdates."""
import argparse
import sqlite3
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,default=Path('data/tg_kab.sqlite3'))
    args = parser.parse_args()
    if not args.database.exists():
        raise SystemExit('Спочатку запустіть бота.')
    conn = sqlite3.connect(args.database.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        rows = conn.execute('SELECT chat_id,chat_type FROM bot_chats ORDER BY last_seen DESC').fetchall()
        for chat_id,chat_type in rows:
            print('%s\t%s' % (chat_id,chat_type))
        if not rows:
            print('Попросіть користувача натиснути Start. Працюючий бот запише ID чату.')
    finally:
        conn.close()


if __name__ == '__main__':
    main()
