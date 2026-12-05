"""Durable snapshots, history, fenced lease and a per-part notification outbox."""
import json
import sqlite3
import threading
import time
import uuid
from .schedule import next_slot
from .core import changes, report, stats, verified_summary

SCHEMA = '''
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS grade_state(id INTEGER PRIMARY KEY CHECK(id=1), snapshot TEXT,
 revision INTEGER NOT NULL DEFAULT 0, checked REAL, next_check REAL NOT NULL DEFAULT 0,
 error TEXT, notifications INTEGER NOT NULL DEFAULT 1);
INSERT OR IGNORE INTO grade_state(id) VALUES(1);
CREATE TABLE IF NOT EXISTS grade_lease(id INTEGER PRIMARY KEY CHECK(id=1),token TEXT,expires REAL NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO grade_lease(id) VALUES(1);
CREATE TABLE IF NOT EXISTS grade_history(revision INTEGER PRIMARY KEY,snapshot TEXT NOT NULL,
 changes TEXT NOT NULL,report TEXT NOT NULL,averages TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS grade_outbox(id TEXT PRIMARY KEY,revision INTEGER NOT NULL,part INTEGER NOT NULL,
 text TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',message_id INTEGER,attempts INTEGER NOT NULL DEFAULT 0,
 next_attempt REAL NOT NULL DEFAULT 0);
'''


def chunks(text, limit=3800):
    result = []; part = ''; units = 0
    for line in text.splitlines(keepends=True):
        for ch in line:
            n = len(ch.encode('utf-16-le'))//2
            if units+n > limit:
                result.append(part); part = ''; units = 0
            part += ch; units += n
    if part: result.append(part)
    return result


class GradeStore:
    def __init__(self, path):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        columns = {r[1] for r in self.db.execute('PRAGMA table_info(grade_state)')}
        if 'last_attempt' not in columns: self.db.execute('ALTER TABLE grade_state ADD COLUMN last_attempt REAL')
        # A process killed during send may already have delivered it. Never replay blindly.
        self.db.execute("UPDATE grade_outbox SET status='uncertain' WHERE status='sending'")
        self.db.commit()

    def status(self):
        with self.lock:
            s = dict(self.db.execute('SELECT * FROM grade_state WHERE id=1').fetchone())
            s['snapshot'] = json.loads(s['snapshot']) if s['snapshot'] else None
            s['pending'] = self.db.execute("SELECT COUNT(*) FROM grade_outbox WHERE status IN ('pending','uncertain','sending')").fetchone()[0]
            lease = self.db.execute('SELECT token,expires FROM grade_lease WHERE id=1').fetchone()
            s['checking'] = bool(lease['token'] and lease['expires'] > time.time())
            return s

    def claim(self, force=False):
        now = time.time(); token = uuid.uuid4().hex
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if not force and self.db.execute('SELECT next_check FROM grade_state').fetchone()[0] > now:
                return None
            result = self.db.execute('UPDATE grade_lease SET token=?,expires=? WHERE id=1 AND expires<?', (token, now+600, now))
            if result.rowcount: self.db.execute('UPDATE grade_state SET last_attempt=? WHERE id=1',(now,))
            return token if result.rowcount else None

    def commit(self, token, snapshot, interval=900, five_weight='10', formatted=None):
        if snapshot.get('complete') is not True or not snapshot.get('subjects'):
            raise ValueError('Incomplete snapshot')
        now = time.time()
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            lease = self.db.execute('SELECT token,expires FROM grade_lease').fetchone()
            if lease['token'] != token or lease['expires'] <= now:
                raise ValueError('Lease lost')
            state = self.status(); previous = state['snapshot']; delta = changes(previous, snapshot)
            revision = state['revision'] + bool(delta)
            text = report(snapshot, delta, five_weight=five_weight, previous=previous)
            if formatted: text = verified_summary(formatted, text)
            if delta:
                self.db.execute('INSERT INTO grade_history VALUES(?,?,?,?,?,?)', (revision,
                    json.dumps(snapshot, ensure_ascii=False), json.dumps(delta, ensure_ascii=False), text,
                    json.dumps({s['name']: stats(s, five_weight) for s in snapshot['subjects']}), now))
                if state['notifications']:
                    for part, body in enumerate(chunks(text)):
                        self.db.execute('INSERT OR IGNORE INTO grade_outbox(id,revision,part,text) VALUES(?,?,?,?)',
                            (f'{revision}:{part}', revision, part, body))
            self.db.execute('UPDATE grade_state SET snapshot=?,revision=?,checked=?,next_check=?,error=NULL WHERE id=1',
                (json.dumps(snapshot, ensure_ascii=False), revision, now, next_slot(lease['expires']-600)))
            self.db.execute('UPDATE grade_lease SET token=NULL,expires=0 WHERE token=?', (token,))
            return {'changed': bool(delta), 'text': text, 'changes': delta, 'revision': revision}

    def fail(self, token, code):
        with self.lock, self.db:
            if self.db.execute('SELECT token FROM grade_lease').fetchone()[0] == token:
                previous = self.db.execute('SELECT error FROM grade_state WHERE id=1').fetchone()[0]
                if code == 'manual_login' and previous != code:
                    self.db.execute('INSERT INTO grade_outbox(id,revision,part,text) VALUES(?,0,0,?)',
                        ('auth:'+uuid.uuid4().hex, 'Grade Monitor: нужен ручной вход в дневник. Откройте раздел «Оценки» в приложении. Попытки авторизации остановлены.'))
                self.db.execute('UPDATE grade_state SET error=?,next_check=? WHERE id=1', (code, next_slot(time.time())))
                self.db.execute('UPDATE grade_lease SET token=NULL,expires=0 WHERE token=?', (token,))

    def notifications(self, enabled=None):
        with self.lock, self.db:
            current = bool(self.db.execute('SELECT notifications FROM grade_state').fetchone()[0])
            value = not current if enabled is None else bool(enabled)
            self.db.execute('UPDATE grade_state SET notifications=? WHERE id=1', (int(value),))
            if not value:
                self.db.execute("UPDATE grade_outbox SET status='muted' WHERE status='pending'")
            return value

    def history(self, limit=5):
        with self.lock:
            return [dict(r) for r in self.db.execute('SELECT revision,snapshot,changes,report,created FROM grade_history ORDER BY revision DESC LIMIT ?', (limit,))]

    def pending(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM grade_outbox WHERE status='pending' AND next_attempt<=? ORDER BY revision,part", (time.time(),))]

    def delivery(self, key, state, message_id=None):
        with self.lock, self.db:
            self.db.execute('UPDATE grade_outbox SET status=?,message_id=COALESCE(?,message_id),attempts=attempts+1,next_attempt=? WHERE id=?',
                (state, message_id, time.time()+60, key))

    def close(self):
        self.db.close()
