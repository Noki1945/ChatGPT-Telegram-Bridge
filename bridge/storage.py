import json
import os
import sqlite3
import threading
from pathlib import Path


def data_dir():
    path = Path(os.environ.get('LOCALAPPDATA', Path.home() / '.local/share')) / 'ChatGPT Telegram Bridge'
    path.mkdir(parents=True, exist_ok=True)
    return path


class Store:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS dialogs(id INTEGER PRIMARY KEY AUTOINCREMENT,chat INTEGER NOT NULL,
          account TEXT NOT NULL,title TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP,
          model TEXT DEFAULT '',effort TEXT DEFAULT '',watch INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,dialog INTEGER REFERENCES dialogs ON DELETE CASCADE,
          role TEXT,content TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS links(chat INTEGER,message INTEGER,dialog INTEGER REFERENCES dialogs ON DELETE CASCADE,
          PRIMARY KEY(chat,message));
        CREATE TABLE IF NOT EXISTS active(chat INTEGER,account TEXT,dialog INTEGER REFERENCES dialogs ON DELETE CASCADE,
          PRIMARY KEY(chat,account));
        CREATE TABLE IF NOT EXISTS inbox(id INTEGER PRIMARY KEY,payload TEXT,status TEXT DEFAULT 'pending',
          created TEXT DEFAULT CURRENT_TIMESTAMP);
        ''')
        # Interrupted jobs are not blindly replayed: the remote request may already have run.
        self.execute("UPDATE inbox SET status='interrupted' WHERE status='running'")

    def execute(self, sql, args=()):
        with self.lock, self.db:
            return self.db.execute(sql, args)

    def rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def get(self, key, default=None):
        rows = self.rows('SELECT value FROM settings WHERE key=?', (key,))
        return json.loads(rows[0]['value']) if rows else default

    def set(self, key, value):
        self.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, json.dumps(value)))

    def create(self, chat, account, title='Новый диалог'):
        with self.lock, self.db:
            cur = self.db.execute('INSERT INTO dialogs(chat,account,title,model) VALUES(?,?,?,?)',
                                  (chat, account, title[:70], self.get('model', '')))
            did = cur.lastrowid
            self.db.execute('INSERT OR REPLACE INTO active VALUES(?,?,?)', (chat, account, did))
            return did

    def reset_dialogs(self):
        with self.lock,self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if self.db.execute("SELECT 1 FROM inbox WHERE status IN ('pending','running') LIMIT 1").fetchone():
                raise ValueError('Дождитесь завершения запросов перед сбросом истории.')
            for table in ('links','active','messages','dialogs'):
                self.db.execute('DELETE FROM '+table)
            self.db.execute("UPDATE inbox SET payload='{}'")
            self.db.execute("DELETE FROM sqlite_sequence WHERE name='dialogs'")

    def find_title(self, title, chat, account):
        from .commands import normalize_title
        target = normalize_title(title)
        matches = [d for d in self.rows('SELECT id,title FROM dialogs WHERE chat=? AND account=?', (chat, account))
                   if normalize_title(d['title']) == target]
        if not matches:
            raise ValueError('Диалог с таким названием не найден. /l — список, /0 — новый.')
        if len(matches) > 1:
            raise ValueError('Есть одинаковые названия. Выберите по номеру: ' + ', '.join('/' + str(d['id']) for d in matches))
        return matches[0]['id']

    def dialog(self, did, chat=None, account=None):
        rows = self.rows('SELECT * FROM dialogs WHERE id=?', (did,))
        if not rows or (chat is not None and rows[0]['chat'] != chat) or (account is not None and rows[0]['account'] != account):
            raise ValueError('Диалог не найден в этом чате и аккаунте.')
        return rows[0]

    def select(self, did, chat, account):
        self.dialog(did, chat, account)
        self.execute('INSERT OR REPLACE INTO active VALUES(?,?,?)', (chat, account, did))

    def current(self, chat, account):
        rows = self.rows('SELECT dialog FROM active WHERE chat=? AND account=?', (chat, account))
        return rows[0]['dialog'] if rows else self.create(chat, account)

    def link(self, chat, message, did):
        self.execute('INSERT OR REPLACE INTO links VALUES(?,?,?)', (chat, message, did))

    def linked(self, chat, message):
        rows = self.rows('SELECT dialog FROM links WHERE chat=? AND message=?', (chat, message))
        return rows[0]['dialog'] if rows else None

    def append(self, did, role, content):
        self.execute('INSERT INTO messages(dialog,role,content) VALUES(?,?,?)', (did, role, json.dumps(content, ensure_ascii=False)))

    def history(self, did):
        return [dict(role=r['role'], content=json.loads(r['content'])) for r in self.rows('SELECT * FROM messages WHERE dialog=? ORDER BY id', (did,))]

    def delete(self, did):
        self.execute('DELETE FROM dialogs WHERE id=?', (did,))

    def export(self, did, path):
        obj = dict(self.dialog(did), messages=self.history(did))
        if Path(path).suffix.lower() == '.json':
            text = json.dumps(obj, ensure_ascii=False, indent=2)
        else:
            text = f"# {obj['id']}. {obj['title']}\n\n" + '\n\n'.join(
                f"## {m['role']}\n\n" + (m['content'] if isinstance(m['content'], str) else '\n'.join(
                    p.get('text', '[Изображение]') for p in m['content'])) for m in obj['messages'])
        Path(path).write_text(text, encoding='utf-8')

    def enqueue(self, update_id, payload):
        with self.lock, self.db:
            return self.db.execute('INSERT OR IGNORE INTO inbox(id,payload) VALUES(?,?)',
                                   (update_id, json.dumps(payload))).rowcount == 1
