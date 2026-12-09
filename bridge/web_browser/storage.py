"""A separate prototype database; never opens the live bridge database."""
import json
import sqlite3
import time

from .policy import BrowserError


class BrowserStore:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS chats(profile TEXT,user INTEGER,number INTEGER,path TEXT,
          PRIMARY KEY(profile,user,number));
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,profile TEXT,user INTEGER,number INTEGER,
          prompt TEXT,state TEXT,result TEXT,created REAL);
        ''')
        with self.db:
            self.db.execute("UPDATE jobs SET state='uncertain' WHERE state='running'")
            # A local prototype is not the Telegram delivery outbox. Explicitly
            # resubmit queued work after restart; never silently lose/replay it.
            self.db.execute("UPDATE jobs SET state='interrupted' WHERE state='queued'")

    def new_chat(self, profile, user):
        if not isinstance(user, int) or user <= 0:
            raise ValueError('Invalid user')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            number = self.db.execute('SELECT COALESCE(MAX(number),0)+1 FROM chats WHERE profile=? AND user=?', (profile,user)).fetchone()[0]
            path = f'/chat/{user}/{number}'
            self.db.execute('INSERT INTO chats VALUES(?,?,?,?)', (profile,user,number,path))
        return number

    def chat(self, profile, user, number):
        row = self.db.execute('SELECT * FROM chats WHERE profile=? AND user=? AND number=?', (profile,user,number)).fetchone()
        if row is None: raise BrowserError('not_found', 'Диалог этого пользователя не найден.')
        return dict(row)

    def chats(self, profile, user):
        return [dict(r) for r in self.db.execute('SELECT number,path FROM chats WHERE profile=? AND user=? ORDER BY number', (profile,user))]

    def enqueue(self, identity, profile, user, number, prompt):
        self.chat(profile,user,number)
        if not prompt.strip() or len(prompt.encode()) > 16000:
            raise BrowserError('input_limit', 'Пустой или слишком большой запрос.')
        with self.db:
            self.db.execute('INSERT INTO jobs VALUES(?,?,?,?,?,?,NULL,?)',
                (identity,profile,user,number,prompt,'queued',time.time()))

    def state(self, identity, state, result=None):
        with self.db:
            self.db.execute('UPDATE jobs SET state=?,result=? WHERE id=?',
                (state,json.dumps(result,ensure_ascii=False) if result is not None else None,identity))

    def job(self, identity):
        row = self.db.execute('SELECT * FROM jobs WHERE id=?', (identity,)).fetchone()
        return dict(row) if row else None

    def close(self): self.db.close()
