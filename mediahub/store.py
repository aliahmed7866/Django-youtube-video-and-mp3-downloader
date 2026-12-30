import sqlite3
import time
import uuid
import json
from contextlib import contextmanager
from urllib.parse import urlsplit
from .organize import organize
from .runtime import on_phone
from .transfer_policy import DOWNLOAD_DELAYS, MAX_PARALLEL, SPEED_LIFETIME
from .series_store import SeriesStore, init_series
from .subtitle_status import job_record


def parallel_downloads(db):
    row = db.execute("SELECT value FROM settings WHERE key='parallel_downloads'").fetchone()
    return int(row[0]) if row and row[0] in ('1', '2', '3') else (1 if on_phone() else 2)


def source_platform(active_url, url):
    try:
        host = (urlsplit(active_url or url).hostname or '').rstrip('.')
    except ValueError:
        return 'web'
    for domain, name in (('youtube.com', 'YouTube'), ('youtu.be', 'YouTube'), ('x.com', 'X/Twitter'),
                         ('twitter.com', 'X/Twitter'), ('instagram.com', 'Instagram'), ('tiktok.com', 'TikTok')):
        if host == domain or host.endswith('.' + domain):
            return name
    return 'web'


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
            for name, definition in (('stage', "TEXT NOT NULL DEFAULT ''"), ('stage_at', 'REAL NOT NULL DEFAULT 0'),
                                     ('speed_bps', 'REAL NOT NULL DEFAULT 0'),
                                     ('speed_at', 'REAL NOT NULL DEFAULT 0'),
                                     ('retry_count', 'INTEGER NOT NULL DEFAULT 0'),
                                     ('retry_at', 'REAL NOT NULL DEFAULT 0'),
                                     ('retry_sources', "TEXT NOT NULL DEFAULT '[]'"),
                                     ('download_deadline', 'REAL NOT NULL DEFAULT 0')):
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

    def list(self, limit=200, singles=False, *, text='', status='all', media='all', platform='all'):
        """Filter before limiting history, without loading every job into the phone UI."""
        where, params = [], []
        if singles:
            where.append("j.batch_id=''")
        if status == 'active':
            where.append("j.status IN ('queued','downloading','processing','cancelling')")
        elif status != 'all':
            where.append('j.status=?')
            params.append(status)
        if media != 'all':
            where.append('j.kind=?')
            params.append(media)
        if platform != 'all':
            where.append('platform(j.active_url, j.url)=?')
            params.append(platform)
        if text:
            where.append('matches(j.title, j.episode_label, j.url, j.active_url, b.name)')
        clause = ' AND '.join(where) if where else '1'
        join = 'LEFT JOIN batches b ON b.id=j.batch_id' if text else ''
        sql = f"""SELECT j.* FROM jobs j {join} WHERE {clause}
                  ORDER BY j.status IN ('queued','downloading','processing','cancelling') DESC,
                           j.created DESC, j.id LIMIT ?"""
        with self.connect() as db:
            db.create_function('platform', 2, source_platform)
            if text:
                query = text.casefold()

                def matches(title, label, url, active, collection):
                    fields = (title, label, url, active, collection)
                    if any(query in (field or '').casefold() for field in fields):
                        return True
                    site = source_platform(active, url)
                    return site != 'web' and query in site.casefold()

                db.create_function('matches', 5, matches)
            return [job_record(row) for row in db.execute(sql, (*params, limit))]

    def summary(self):
        with self.connect() as db:
            counts = dict(db.execute('SELECT status, count(*) FROM jobs GROUP BY status'))
            paused = db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
            speed = db.execute("""SELECT sum(speed_bps) FROM jobs WHERE status='downloading'
                                  AND stage='download' AND speed_at>=?""", (time.time()-SPEED_LIFETIME,)).fetchone()[0]
            return {'counts': counts, 'total': sum(counts.values()), 'paused': bool(paused and paused[0] == '1'),
                    'parallel_downloads': parallel_downloads(db), 'speed_bps': speed or 0}

    def set_parallel(self, value):
        if type(value) is not int or not 1 <= value <= MAX_PARALLEL:
            raise ValueError('Choose 1, 2 or 3 simultaneous downloads.')
        with self.connect() as db:
            db.execute("INSERT INTO settings VALUES ('parallel_downloads', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(value),))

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
        assert fields.keys() <= {'status', 'progress', 'speed_bps', 'title', 'filename', 'error', 'stage', 'stage_at', 'active_url',
                                 'subtitle_status', 'subtitle_languages', 'subtitle_count'}
        if isinstance(fields.get('subtitle_languages'), list):
            fields['subtitle_languages'] = json.dumps(fields['subtitle_languages'])
        if 'speed_bps' in fields:
            fields['speed_at'] = time.time()
        with self.connect() as db:
            db.execute('UPDATE jobs SET ' + ','.join(k+'=?' for k in fields) + ' WHERE id=?', (*fields.values(), ident))
            if fields.get('status') == 'complete':
                organize(db, ident)

    def claim(self, running=0):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            paused = db.execute("SELECT value FROM settings WHERE key='paused'").fetchone()
            if (paused and paused[0] == '1') or running >= parallel_downloads(db):
                return None
            now = time.time()
            # Keep additional browser downloads queued instead of starting
            # a second downloader and timing it out waiting for Chromium.
            browser_busy = on_phone() and db.execute("""SELECT 1 FROM jobs WHERE mode='browser'
                AND status IN ('downloading','processing','cancelling') LIMIT 1""").fetchone() is not None
            row = db.execute("""SELECT id FROM jobs WHERE status='queued' AND retry_at<=?
                                AND (?=0 OR mode<>'browser')
                                AND batch_id NOT IN (SELECT id FROM batches WHERE paused=1)
                                ORDER BY created, position LIMIT 1""", (now, browser_busy)).fetchone()
            if row:
                db.execute("""UPDATE jobs SET status='downloading',retry_at=0,speed_bps=0,
                              download_deadline=CASE WHEN download_deadline=0 THEN ? ELSE download_deadline END
                              WHERE id=?""", (now + 7200, row['id']))
                return job_record(db.execute("SELECT * FROM jobs WHERE id=?", (row['id'],)).fetchone())

    def fail_attempt(self, ident, error, retry_sources):
        """Release the slot during backoff. A concurrent cancellation always wins."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status,retry_count,download_deadline FROM jobs WHERE id=?', (ident,)).fetchone()
            if not row:
                return
            if row['status'] == 'cancelling':
                db.execute("UPDATE jobs SET status='cancelled',speed_bps=0 WHERE id=?", (ident,))
                return
            if row['status'] not in ('downloading', 'processing'):
                return
            count, now = row['retry_count'], time.time()
            if retry_sources and count < len(DOWNLOAD_DELAYS):
                delay = DOWNLOAD_DELAYS[count]
                if now + delay < row['download_deadline']:
                    db.execute("""UPDATE jobs SET status='queued',progress=0,speed_bps=0,stage='retry',
                                  stage_at=?,retry_count=?,retry_at=?,retry_sources=?,error='' WHERE id=?""",
                               (now, count+1, now+delay, json.dumps(retry_sources), ident))
                    return count+1, delay
            db.execute("UPDATE jobs SET status='failed',speed_bps=0,error=? WHERE id=?", (error, ident))

    def recover(self):
        with self.connect() as db:
            db.execute("UPDATE jobs SET status='cancelled' WHERE status='cancelling'")
            db.execute("UPDATE jobs SET status='failed',error='Service restarted. Retry this download.' WHERE status IN ('downloading','processing')")
