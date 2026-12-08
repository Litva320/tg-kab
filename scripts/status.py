"""Локальна перевірка стану без підключення до Telegram або читання сесії."""
import argparse
import json
import sqlite3
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,default=Path('data/tg_kab.sqlite3'))
    parser.add_argument('--decisions',type=int,default=10)
    parser.add_argument('--wrong',type=int,help='Номер помилкового сповіщення')
    parser.add_argument('--note',default='Позначено власником як помилку')
    args = parser.parse_args()
    mode = 'rw' if args.wrong else 'ro'
    connection = sqlite3.connect(args.database.resolve().as_uri()+'?mode='+mode,uri=True)
    connection.row_factory = sqlite3.Row
    try:
        if args.wrong:
            from datetime import datetime, timezone
            if not connection.execute('SELECT 1 FROM notifications WHERE id=?',(args.wrong,)).fetchone():
                raise SystemExit('Сповіщення не знайдено')
            with connection:
                connection.execute('INSERT INTO feedback(notification_id,note,created_at) VALUES (?,?,?)',
                                   (args.wrong,args.note,datetime.now(timezone.utc).isoformat()))
            print('Позначку збережено.')
        status = args.database.parent/'status.json'
        if status.exists():
            data = json.loads(status.read_text())
            print('Остання перевірка:',data['updated_at'])
            print('Telegram:', 'підключено' if data['connected'] else 'відключено')
        for row in connection.execute('SELECT * FROM source_health ORDER BY channel'):
            print(row['channel'], 'доступний' if row['ok'] else 'НЕДОСТУПНИЙ',row['checked_at'])
        print('\nДоставка:')
        for row in connection.execute('SELECT status,count(*) AS total FROM deliveries GROUP BY status'):
            print(row['status'],row['total'])
        print('\nОстанні рішення фільтра:')
        for row in connection.execute('SELECT channel,message_id,reason,fragment FROM decisions ORDER BY id DESC LIMIT ?', (max(0,min(args.decisions,100)),)):
            print(row['channel'],row['message_id'],row['reason'],row['fragment'])
        print('\nОстанні сповіщення:')
        for row in connection.execute('SELECT id,text FROM notifications ORDER BY id DESC LIMIT 10'):
            print(row['id'],row['text'].replace('\n',' | '))
    finally:
        connection.close()


if __name__ == '__main__':
    main()
