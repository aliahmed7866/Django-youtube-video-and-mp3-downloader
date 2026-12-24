import sqlite3
import time
import uuid
import json
from contextlib import contextmanager
from .organize import organize
from .series_store import SeriesStore, init_series
from .subtitle_status import job_record


class Store(SeriesStore):
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / 'jobs.sqlite3'
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            db.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, url TEXT NOT NULL, kind TEXT NOT NULL,
                quality TEXT NOT NULL, status TEXT NOT NULL, progress REAL DEFAULT 0,
                title TEXT DEFAULT '', filename TEXT DEFAULT '', error TEXT DEFAULT '',
                created REAL NOT NULL)''')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(jobs)')}
            if 'mode' not in columns:
                db.execute("ALTER TABLE jobs ADD COLUMN mode TEXT NOT NULL DEFAULT 'auto'")
            for name, definition in (('stage', "TEXT NOT NULL DEFAULT ''"), ('stage_at', 'REAL NOT NULL DEFAULT 0')):
                if name not in columns:
                    db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
            for name, definition in (('subtitle_status', "TEXT NOT NULL DEFAULT 'unknown'"),
                                     ('subtitle_languages', "TEXT NOT NULL DEFAULT '[]'"),
                                     ('subtitle_count', 'INTEGER NOT NULL DEFAULT 0')):
                if name not in columns:
                    db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
            init_series(db, columns)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def list(self, limit=200, singles=False):
        with self.connect() as db:
            where = "WHERE batch_id=''" if singles else ""
            return [job_record(x) for x in db.execute(f"SELECT * FROM jobs {where} ORDER BY status IN ('queued','downloading','processing','cancelling') DESC, created DESC LIMIT ?", (limit,))]

    def summary(self):
        with self.connect() as db:
            counts = dict(db.execute('SELECT status, count(*) FROM jobs GROUP BY status'))
            paused = db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
            return {'counts': counts, 'total': sum(counts.values()), 'paused': bool(paused and paused[0] == '1')}

    def pause(self, paused):
        with self.connect() as db:
            db.execute("INSERT INTO settings VALUES ('paused', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ('1' if paused else '0',))

    def get(self, ident):
        with self.connect() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
            return job_record(row) if row else None

    def add(self, url, kind, quality, mode='auto', backups=None):
        if mode not in ('auto', 'browser'):
            raise ValueError('Choose automatic or browser playback.')
        ident = uuid.uuid4().hex
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM jobs WHERE url=? AND kind=? AND quality=? AND mode=? AND status IN ('queued','downloading','processing','cancelling')", (url, kind, quality, mode)).fetchone():
                raise ValueError('This video and quality are already in your queue.')
            if db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','downloading','processing','cancelling')").fetchone()[0] >= self.queue_limit:
                raise ValueError('Queue is full. Wait for a download to finish.')
            db.execute('INSERT INTO jobs (id,url,kind,quality,status,created,mode,backups) VALUES (?,?,?,?,?,?,?,?)',
                       (ident, url, kind, quality, 'queued', time.time(), mode, json.dumps(backups or [])))
        return self.get(ident)

    def update(self, ident, **fields):
        assert fields.keys() <= {'status', 'progress', 'title', 'filename', 'error', 'stage', 'stage_at', 'active_url',
                                 'subtitle_status', 'subtitle_languages', 'subtitle_count'}
        if isinstance(fields.get('subtitle_languages'), list):
            fields['subtitle_languages'] = json.dumps(fields['subtitle_languages'])
        with self.connect() as db:
            db.execute('UPDATE jobs SET ' + ','.join(k+'=?' for k in fields) + ' WHERE id=?', (*fields.values(), ident))
            if fields.get('status') == 'complete':
                organize(db, ident)

    def claim(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            paused = db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
            if paused and paused[0] == '1':
                return None
            row = db.execute("SELECT * FROM jobs WHERE status='queued' AND batch_id NOT IN (SELECT id FROM batches WHERE paused=1) ORDER BY created, position LIMIT 1").fetchone()
            if row:
                db.execute("UPDATE jobs SET status='downloading' WHERE id=?", (row['id'],))
                return job_record(row)

    def recover(self):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='cancelled' WHERE status='cancelling'")
            db.execute("UPDATE jobs SET status='failed',error='Service restarted. Retry this download.' WHERE status IN ('downloading','processing')")
