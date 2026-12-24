"""Collection progress and removal of settled, explicitly selected downloads."""
import re
import shutil

from flask import jsonify, request

from .vlc import ready_path

SETTLED = {'complete', 'failed', 'cancelled'}


def collection_items(store, ident):
    jobs = store.batch_jobs(ident)
    for job in jobs:
        path = ready_path(store, job)
        try:
            job['file_bytes'] = path.stat().st_size if path else 0
        except OSError:
            job['file_bytes'] = 0
    return jobs


def cleanup_removed(store, ids=None):
    # A crash after the database commit must not leave a season on disk forever.
    with store.connect() as db:
        pending = db.execute('SELECT id FROM pending_removals').fetchall()
    downloads = store.root / 'downloads'
    if downloads.is_symlink():
        return not pending
    done = []
    for row in pending:
        ident = row['id']
        if ids is not None and ident not in ids:
            continue
        if not re.fullmatch('[a-f0-9]{32}', ident):
            continue
        folder = downloads / ident
        try:
            if folder.is_symlink():
                folder.unlink()
            elif folder.exists():
                shutil.rmtree(folder)
            done.append((ident,))
        except OSError:
            continue
    if done:
        with store.connect() as db:
            db.executemany('DELETE FROM pending_removals WHERE id=?', done)
    return len(done) == (len(ids) if ids is not None else len(pending))


def install_collections(app, store, cast):
    cleanup_removed(store)

    @app.post('/api/series/<ident>/ungroup')
    def ungroup(ident):
        with cast.lock:
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM batches WHERE id=? AND auto_key IS NOT NULL', (ident,)).fetchone():
                    return jsonify(error='Choose an automatic collection.'), 409
                jobs = db.execute('SELECT id,status FROM jobs WHERE batch_id=?', (ident,)).fetchall()
                if any(job['status'] != 'complete' for job in jobs):
                    return jsonify(error='Wait for the collection to finish.'), 409
                # Empty keys opt these items out of future scans, including after restart.
                db.execute("""UPDATE jobs SET batch_id='',position=0,episode_label='',auto_key='',auto_number=NULL
                              WHERE batch_id=?""", (ident,))
                db.execute('DELETE FROM batches WHERE id=?', (ident,))
            cast.discard_if_overlap([job['id'] for job in jobs])
        return jsonify(ungrouped=len(jobs))

    @app.post('/api/series/<ident>/watched')
    def watched(ident):
        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or not isinstance(data.get('id'), str)
                or type(data.get('watched')) is not bool or type(data.get('through', False)) is not bool
                or (data.get('through') and not data['watched'])):
            return jsonify(error='Choose an item and a watch status.'), 400
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = db.execute('SELECT * FROM jobs WHERE batch_id=? AND id=?', (ident, data['id'])).fetchone()
            if not job:
                return jsonify(error='Item not found in this collection.'), 404
            if job['status'] != 'complete' or (data['watched'] and not ready_path(store, job)):
                return jsonify(error='Only saved items can be marked watched.'), 409
            ids = [job['id']]
            if data.get('through'):
                ids = [row['id'] for row in db.execute(
                    'SELECT * FROM jobs WHERE batch_id=? AND position<=?', (ident, job['position']))
                       if ready_path(store, row)]
            db.executemany('UPDATE jobs SET watched=? WHERE id=?', [(data['watched'], key) for key in ids])
        return jsonify(updated=len(ids))

    def remove(ident, scope, expected=None):
        # Serialize verification with retries, worker claims and cast preparation.
        with cast.lock:
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if scope == 'single':
                    rows = db.execute('SELECT * FROM jobs WHERE id=?', (ident,)).fetchall()
                else:
                    rows = db.execute('SELECT * FROM jobs WHERE batch_id=? ORDER BY position, created', (ident,)).fetchall()
                if not rows:
                    return jsonify(error='Download or collection no longer exists.'), 404
                group = rows[0]['batch_id']
                if scope == 'watched':
                    rows = [row for row in rows if row['watched'] and row['status'] == 'complete']
                ids = [row['id'] for row in rows]
                if not ids or (scope != 'single' and expected != ids):
                    return jsonify(error='The selection changed. Check the items and try again.'), 409
                if any(row['status'] not in SETTLED for row in rows):
                    return jsonify(error='Cancel remaining downloads and wait for them to stop before deleting.'), 409
                if any(not re.fullmatch('[a-f0-9]{32}', key) for key in ids) or (store.root / 'downloads').is_symlink():
                    return jsonify(error='Check the download directory before deleting.'), 409
                db.executemany('INSERT INTO pending_removals(id) VALUES (?)', [(key,) for key in ids])
                db.executemany('DELETE FROM jobs WHERE id=?', [(key,) for key in ids])
                if group:
                    db.execute('DELETE FROM batches WHERE id=? AND NOT EXISTS (SELECT 1 FROM jobs WHERE batch_id=?)',
                               (group, group))
            cast.discard_if_overlap(ids)
        if not cleanup_removed(store, set(ids)):
            return jsonify(error='Removed from Library. Some files could not be cleared. Media Hub will retry on restart.'), 500
        return ('', 204) if scope == 'single' else jsonify(removed=len(ids))

    @app.delete('/api/jobs/<ident>')
    def delete(ident):
        return remove(ident, 'single')

    @app.delete('/api/series/<ident>')
    def delete_collection(ident):
        request.max_content_length = 32768
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data.get('scope') not in ('all', 'watched') or not isinstance(data.get('ids'), list):
            return jsonify(error='Confirm which collection items to delete.'), 400
        return remove(ident, data['scope'], data['ids'])
