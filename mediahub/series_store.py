"""Persistent, ordered episode queues and user-managed source bookmarks."""
import hashlib
import json
import time
import uuid
from .subtitle_status import job_record
from .organize import organize

def init_series(db, columns):
    db.execute('''CREATE TABLE IF NOT EXISTS batches (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, created REAL NOT NULL,
        paused INTEGER NOT NULL DEFAULT 0, token TEXT UNIQUE, fingerprint TEXT NOT NULL)''')
    if 'auto_key' not in {row['name'] for row in db.execute('PRAGMA table_info(batches)')}:
        db.execute('ALTER TABLE batches ADD COLUMN auto_key TEXT')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS batch_auto_key ON batches(auto_key)')
    for name, definition in (
            ('auto_key', 'TEXT'), ('auto_number', 'REAL'),
            ('watched', 'INTEGER NOT NULL DEFAULT 0'), ('batch_id', "TEXT NOT NULL DEFAULT ''"), ('position', 'INTEGER NOT NULL DEFAULT 0'),
            ('episode_label', "TEXT NOT NULL DEFAULT ''"), ('backups', "TEXT NOT NULL DEFAULT '[]'"),
            ('active_url', "TEXT NOT NULL DEFAULT ''")):
        if name not in columns:
            db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
    db.execute('CREATE INDEX IF NOT EXISTS jobs_auto_key ON jobs(auto_key, auto_number)')
    organize(db)
    db.execute('CREATE TABLE IF NOT EXISTS pending_removals (id TEXT PRIMARY KEY)')
    db.execute('CREATE INDEX IF NOT EXISTS jobs_batch ON jobs(batch_id, position)')
    db.execute('CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(status, created)')
    db.execute('''CREATE TABLE IF NOT EXISTS sources (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, mode TEXT NOT NULL)''')


class SeriesStore:
    queue_limit = 1000

    def begin_source(self, ident, url):
        with self.connect() as db:
            changed = db.execute("UPDATE jobs SET active_url=?,progress=0,speed_bps=0,status='downloading',subtitle_status='unknown',subtitle_languages='[]',subtitle_count=0 WHERE id=? AND status IN ('queued','downloading','processing')", (url,ident))
            return bool(changed.rowcount)

    def batches(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute('''SELECT b.id, b.name, b.created, b.paused, b.auto_key IS NOT NULL AS automatic, count(j.id) total,
                min(j.kind) kind, sum(j.watched AND j.status='complete') watched,
                (SELECT n.id FROM jobs n WHERE n.batch_id=b.id AND n.status='complete'
                 AND n.watched=0 ORDER BY n.position LIMIT 1) next_id,
                coalesce(sum(j.status='complete'),0) complete, coalesce(sum(j.status='failed'),0) failed,
                coalesce(sum(j.status='queued'),0) queued, coalesce(sum(j.status='cancelled'),0) cancelled,
                coalesce(sum(j.status IN ('downloading','processing','cancelling')),0) active
                FROM batches b JOIN jobs j ON j.batch_id=b.id GROUP BY b.id ORDER BY b.created DESC''')]

    def batch_jobs(self, ident):
        with self.connect() as db:
            return [job_record(row) for row in db.execute('SELECT * FROM jobs WHERE batch_id=? ORDER BY position, created', (ident,))]

    def add_batch(self, name, entries, kind, quality, mode, token):
        fingerprint = hashlib.sha256(json.dumps([name, entries, kind, quality, mode], sort_keys=True).encode()).hexdigest()
        ident = uuid.uuid4().hex
        added = skipped = 0
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT * FROM batches WHERE token=?', (token,)).fetchone()
            if prior:
                if prior['fingerprint'] != fingerprint:
                    raise ValueError('This preview changed. Preview the episode list again.')
                return {'id': prior['id'], 'existing': True, 'added': 0, 'skipped': 0}
            count = db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','downloading','processing','cancelling')").fetchone()[0]
            fresh = []
            for position, entry in enumerate(entries, 1):
                if db.execute("SELECT 1 FROM jobs WHERE url=? AND kind=? AND quality=? AND mode=? AND status IN ('queued','downloading','processing','cancelling','complete')",
                              (entry['url'], kind, quality, mode)).fetchone():
                    skipped += 1
                else:
                    fresh.append((position, entry))
            if count + len(fresh) > self.queue_limit:
                raise ValueError(f'Queue has room for {max(0, self.queue_limit-count)} more episodes. Select fewer or let downloads finish.')
            if not fresh:
                raise ValueError('These episodes are already queued or saved at this format and quality.')
            now = time.time()
            db.execute('INSERT INTO batches(id,name,created,token,fingerprint) VALUES (?,?,?,?,?)', (ident, name, now, token, fingerprint))
            for position, entry in fresh:
                db.execute('''INSERT INTO jobs(id,url,kind,quality,status,created,mode,batch_id,position,episode_label,backups)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)''', (uuid.uuid4().hex, entry['url'], kind, quality, 'queued',
                    now + position/1000000, mode, ident, position, entry['label'], json.dumps(entry['backups'])))
                added += 1
        return {'id': ident, 'added': added, 'skipped': skipped, 'existing': False}

    def batch_action(self, ident, action):
        result = {}
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM batches WHERE id=?', (ident,)).fetchone():
                raise ValueError('Series not found.')
            if action in ('pause', 'resume'):
                db.execute('UPDATE batches SET paused=? WHERE id=?', (action == 'pause', ident))
            elif action == 'cancel':
                db.execute("UPDATE jobs SET status=CASE WHEN status='queued' THEN 'cancelled' ELSE 'cancelling' END WHERE batch_id=? AND status IN ('queued','downloading','processing')", (ident,))
            elif action == 'retry':
                candidates = db.execute("SELECT * FROM jobs WHERE batch_id=? AND status IN ('failed','cancelled') ORDER BY position", (ident,)).fetchall()
                eligible, seen = [], set()
                for job in candidates:
                    key = (job['url'],job['kind'],job['quality'],job['mode'])
                    if key not in seen and not db.execute("SELECT 1 FROM jobs WHERE id<>? AND url=? AND kind=? AND quality=? AND mode=? AND status IN ('queued','downloading','processing','cancelling','complete')",
                                      (job['id'],job['url'],job['kind'],job['quality'],job['mode'])).fetchone():
                        eligible.append(job['id'])
                        seen.add(key)
                active = db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','downloading','processing','cancelling')").fetchone()[0]
                if active + len(eligible) > self.queue_limit:
                    raise ValueError('Queue is full. Retry the series after other downloads finish.')
                db.executemany("UPDATE jobs SET status='queued',error='',progress=0,stage='',stage_at=0,active_url='',speed_bps=0,retry_count=0,retry_at=0,retry_sources='[]',download_deadline=0,subtitle_status='unknown',subtitle_languages='[]',subtitle_count=0 WHERE id=?", ((job_id,) for job_id in eligible))
                result = {'retried':len(eligible), 'skipped':len(candidates)-len(eligible)}
                db.execute('UPDATE batches SET paused=0 WHERE id=?', (ident,))
            else:
                raise ValueError('Choose pause, resume, retry or cancel.')
        return result

    def change_source(self, ident, url, backups, mode):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchone()
            if not job or job['status'] not in ('failed', 'cancelled', 'queued'):
                raise ValueError('Change the source of a waiting, failed or cancelled episode.')
            if job['status'] != 'queued' and db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','downloading','processing','cancelling')").fetchone()[0] >= self.queue_limit:
                raise ValueError('Queue is full. Wait for a download to finish.')
            if db.execute("SELECT 1 FROM jobs WHERE id<>? AND url=? AND kind=? AND quality=? AND mode=? AND status IN ('queued','downloading','processing','cancelling')", (ident,url,job['kind'],job['quality'],mode)).fetchone():
                raise ValueError('That source is already queued at this format and quality.')
            db.execute("UPDATE jobs SET url=?,backups=?,mode=?,status='queued',error='',progress=0,stage='',stage_at=0,active_url='',speed_bps=0,retry_count=0,retry_at=0,retry_sources='[]',download_deadline=0,subtitle_status='unknown',subtitle_languages='[]',subtitle_count=0 WHERE id=?", (url,json.dumps(backups),mode,ident))

    def sources(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute('SELECT * FROM sources ORDER BY name COLLATE NOCASE')]

    def save_source(self, name, url, mode):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT count(*) FROM sources').fetchone()[0] >= 30:
                raise ValueError('You can keep up to 30 source bookmarks. Remove one first.')
            ident = uuid.uuid4().hex
            db.execute('INSERT INTO sources VALUES (?,?,?,?)', (ident,name,url,mode))
        return ident
