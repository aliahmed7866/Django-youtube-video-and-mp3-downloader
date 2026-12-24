"""Reviewable series imports, source management and streaming archive export."""
import io
import json
import queue
import re
import subprocess
import sys
import tempfile
import threading
import uuid
import zipfile

from flask import abort, jsonify, request, Response
from werkzeug.utils import secure_filename

from .diagnostics import STAGES, stop_process
from .collections import collection_items

MAX_EPISODES = 500


def options(body):
    kind, quality, mode = body.get('kind', 'video'), str(body.get('quality', '720')), body.get('mode', 'browser')
    if kind not in ('video','audio') or quality not in ({'360','480','720','1080'} if kind == 'video' else {'128','192','320'}):
        raise ValueError('Choose a valid format and quality.')
    if mode not in ('auto','browser'):
        raise ValueError('Choose automatic or browser playback.')
    return kind, quality, mode


def entries_from(value, validate):
    if isinstance(value, str):
        lines = [line.strip() for line in value.splitlines() if line.strip()]
        value = []
        for number, line in enumerate(lines, 1):
            parts = [part.strip() for part in line.split('|')]
            label = parts.pop(0) if not parts[0].startswith(('https://','http://')) else f'Episode {number}'
            if not parts:
                raise ValueError(f'Line {number}: add an episode page link.')
            value.append({'url':parts[0], 'label':label, 'backups':parts[1:]})
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_EPISODES:
        raise ValueError(f'Add between 1 and {MAX_EPISODES} episodes per series import.')
    entries, seen = [], set()
    for number, entry in enumerate(value, 1):
        if not isinstance(entry, dict):
            raise ValueError(f'Episode {number}: expected a link and optional backup links.')
        try:
            url = validate(entry.get('url'))
            label = entry.get('label', f'Episode {number}')
            if not isinstance(label, str) or len(label) > 100:
                raise ValueError('Episode labels must be 100 characters or fewer.')
            label = label.strip() or f'Episode {number}'
            backups = entry.get('backups', [])
            if not isinstance(backups, list) or len(backups) > 2:
                raise ValueError('Use at most two backup links for the same episode.')
            backups = list(dict.fromkeys(validate(item) for item in backups))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f'Episode {number}: {exc}') from exc
        if url not in seen:
            seen.add(url)
            entries.append({'url':url, 'label':label.strip(), 'backups':[item for item in backups if item != url]})
    return entries


def discover_page(url, root, language='all'):
    with tempfile.TemporaryDirectory(dir=root) as tmp, (root/'series-discovery.log').open('w') as log:
        with subprocess.Popen([sys.executable,'-m','mediahub.series_discover',url,tmp,language], stdout=subprocess.PIPE,
                              stderr=log, text=True, start_new_session=True) as process:
            try:
                stdout, _ = process.communicate(timeout=75)
            except subprocess.TimeoutExpired:
                stop_process(process)
                raise ValueError('Episode discovery exceeded 75 seconds. Setup diagnostics includes its log.') from None
            result = json.loads(stdout or '{}')
            if process.returncode or not result.get('entries'):
                raise ValueError(result.get('error', 'Episode discovery could not finish. Open setup diagnostics for the log.'))
            return result


def archive_stream(files):
    chunks = queue.Queue(maxsize=8)
    stopped = threading.Event()

    def put(data):
        while not stopped.is_set():
            try:
                chunks.put(data, timeout=.2)
                return
            except queue.Full:
                pass
        raise BrokenPipeError()

    class Output(io.RawIOBase):
        def writable(self):
            return True

        def write(self, data):
            for offset in range(0, len(data), 65536):
                put(bytes(data[offset:offset+65536]))
            return len(data)

    def produce():
        try:
            with zipfile.ZipFile(Output(), 'w', compression=zipfile.ZIP_STORED) as archive:
                for path, name in files:
                    with path.open('rb') as source, archive.open(name, 'w', force_zip64=True) as target:
                        while data := source.read(65536):
                            target.write(data)
        except Exception as exc:
            if not stopped.is_set():
                try:
                    put(exc)
                except BrokenPipeError:
                    pass
        finally:
            if not stopped.is_set():
                try:
                    put(None)
                except BrokenPipeError:
                    pass

    thread = threading.Thread(target=produce, daemon=True, name='series-archive')
    thread.start()
    try:
        while True:
            data = chunks.get()
            if data is None:
                return
            if isinstance(data, Exception):
                raise data
            yield data
    finally:
        stopped.set()
        thread.join(timeout=1)


def install_series(app, store, validate):
    discovery_lock = threading.Lock()

    def body():
        request.max_content_length = 2 * 1024**2
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise ValueError('Expected a JSON object.')
        return value

    def bad(exc):
        return jsonify(error=str(exc)), 400

    @app.get('/api/series')
    def series_list():
        return jsonify(series=store.batches())

    @app.post('/api/series/preview')
    def preview():
        try:
            data = body()
            entries = entries_from(data.get('text', data.get('entries')), validate)
            return jsonify(entries=entries, token=uuid.uuid4().hex, notice='Review episode order, season and sub/dub before queuing. Each backup must be the same episode.')
        except (ValueError, TypeError) as exc:
            return bad(exc)

    @app.post('/api/series/discover')
    def discover():
        if not discovery_lock.acquire(blocking=False):
            return jsonify(error='An episode search is already running.'), 409
        try:
            data = body()
            url = validate(data.get('url'))
            language = data.get('language','all')
            if language not in ('all','sub','dub'):
                raise ValueError('Choose all languages, sub or dub.')
            result = discover_page(url, store.root, language)
            return jsonify(entries=entries_from(result['entries'], validate), name=result.get('title',''),
                           token=uuid.uuid4().hex, notice=(f'Showing explicitly labelled {language} episodes. ' if language != 'all' else '') +
                           ('These links do not specify Sub or Dub. Check the audio on one episode before queuing a season. '
                            if result.get('languages', {}).get('unknown') and language == 'all' else '') +
                           'Review the season and language. Only episodes on this page are included.' +
                           (' The list was limited to 500 episodes.' if result.get('truncated') else ''))
        except (ValueError, TypeError, OSError) as exc:
            return bad(exc)
        finally:
            discovery_lock.release()

    @app.post('/api/series')
    def create():
        try:
            data = body()
            entries = entries_from(data.get('entries'), validate)
            name, token = data.get('name',''), data.get('token','')
            if not isinstance(name, str) or not name.strip() or len(name) > 160:
                raise ValueError('Give this series a name of up to 160 characters.')
            if not isinstance(token, str) or not re.fullmatch('[a-f0-9]{32}', token):
                raise ValueError('Preview the episode list before queuing it.')
            return jsonify(store.add_batch(name.strip(), entries, *options(data), token)), 201
        except (ValueError, TypeError) as exc:
            return bad(exc)

    @app.post('/api/series/<ident>/<action>')
    def action(ident, action):
        try:
            return jsonify(ok=True, **store.batch_action(ident, action))
        except ValueError as exc:
            return bad(exc)

    @app.get('/api/series/<ident>/jobs')
    def episodes(ident):
        return jsonify(jobs=[{**job, 'stage_label':STAGES.get(job['stage'],'')} for job in collection_items(store, ident)])

    @app.get('/api/series/<ident>/archive')
    def archive(ident):
        group = next((group for group in store.batches() if group['id'] == ident), None)
        if not group:
            abort(404)
        files = []
        for job in store.batch_jobs(ident):
            if job['status'] != 'complete':
                continue
            path = (store.root/job['filename']).resolve()
            folder = (store.root/'downloads'/job['id']).resolve()
            if path.is_file() and path.is_relative_to(folder):
                label = secure_filename(job['episode_label'])[:80] or 'Episode'
                files.append((path, f'{job["position"]:04d} - {label}{path.suffix}'))
        if not files:
            return jsonify(error='No completed episodes are ready to save.'), 409
        name = secure_filename(group['name'])[:100] or 'Series'
        return Response(archive_stream(files), mimetype='application/zip', headers={
            'Content-Disposition': f'attachment; filename="{name}.zip"', 'X-Content-Type-Options':'nosniff'})

    @app.post('/api/jobs/<ident>/source')
    def switch_source(ident):
        try:
            data = body()
            entry = entries_from([data], validate)[0]
            mode = data.get('mode','browser')
            if mode not in ('auto','browser'):
                raise ValueError('Choose automatic or browser playback.')
            store.change_source(ident, entry['url'], entry['backups'], mode)
            return jsonify(store.get(ident))
        except (ValueError, TypeError) as exc:
            return bad(exc)

    @app.get('/api/sources')
    def sources():
        return jsonify(sources=store.sources())

    @app.post('/api/sources')
    def save_source():
        try:
            data = body()
            name = data.get('name','')
            if not isinstance(name, str) or not name.strip() or len(name)>80:
                raise ValueError('Give this source a name of up to 80 characters.')
            url = validate(data.get('url'))
            mode = data.get('mode','browser')
            if mode not in ('auto','browser'):
                raise ValueError('Choose automatic or browser playback.')
            return jsonify(id=store.save_source(name.strip(),url,mode)), 201
        except (ValueError, TypeError) as exc:
            return bad(exc)

    @app.delete('/api/sources/<ident>')
    def remove_source(ident):
        with store.connect() as db:
            db.execute('DELETE FROM sources WHERE id=?', (ident,))
        return '', 204
