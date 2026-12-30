import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit

from flask import Flask, abort, jsonify, render_template, request, send_file, session
from .store import Store
from .runtime import on_phone
from .links import extract_shared_link, public_page, social_host
from .editor import install_editor
from .diagnostics import STAGES, browser_tools, check_browser, report
from .series import install_series, entries_from
from .vlc import install_vlc, ready_path
from .collections import install_collections
from .cast import install_cast


def youtube_url(raw):
    if not isinstance(raw, str) or len(raw) > 2048:
        raise ValueError('Paste a valid YouTube video link.')
    parsed = urlsplit(raw.strip())
    if parsed.scheme not in ('https', 'http') or parsed.username or parsed.password or parsed.port not in (None, 80, 443):
        raise ValueError('Use a YouTube video link.')
    host = (parsed.hostname or '').lower()
    if host == 'youtu.be':
        ident = parsed.path.strip('/')
    elif host in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'):
        if parsed.path == '/watch':
            ident = parse_qs(parsed.query).get('v', [''])[0]
        elif parsed.path.startswith(('/shorts/', '/live/', '/embed/')):
            ident = parsed.path.split('/')[2]
        else:
            ident = ''
    else:
        ident = ''
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}', ident):
        raise ValueError('Paste a YouTube video, Shorts, or youtu.be link; playlists are not supported.')
    return 'https://www.youtube.com/watch?v=' + ident


def media_url(raw):
    if not isinstance(raw, str) or len(raw) > 8000:
        raise ValueError('Paste one public video page or direct media link.')
    raw = public_page(raw.strip())
    parsed = urlsplit(raw)
    host = parsed.hostname.lower().rstrip('.')
    if not social_host(host) and host != 't.co':
        return raw
    if parsed.port not in (None, 80, 443):
        raise ValueError('Use the original video post link.')
    if host in ('x.com', 'www.x.com', 'm.x.com', 'mobile.x.com',
                'twitter.com', 'www.twitter.com', 'm.twitter.com', 'mobile.twitter.com'):
        post = re.fullmatch(r'/(?:(?:[A-Za-z0-9_]{1,15}|i/web)/status|statuses)/([0-9]{1,25})(?:/video/([1-9][0-9]?))?/?', parsed.path)
        if post:
            suffix = f'/video/{post[2]}' if post[2] else ''
            return f'https://x.com/i/web/status/{post[1]}{suffix}'
    elif host in ('instagram.com', 'www.instagram.com', 'm.instagram.com'):
        post = re.fullmatch(r'/(?!share/)(?:[A-Za-z0-9_.]+/)?(p|tv|reel|reels)/([A-Za-z0-9_-]{5,64})/?', parsed.path)
        if post:
            # One shortcode can appear under p, reel and reels; normalize for deduplication.
            return f'https://www.instagram.com/p/{post[2]}/'
    elif host in ('tiktok.com', 'www.tiktok.com', 'm.tiktok.com'):
        video = re.fullmatch(r'/@([A-Za-z0-9_.-]+)/video/([0-9]{10,25})/?', parsed.path)
        if video:
            return f'https://www.tiktok.com/@{video[1]}/video/{video[2]}'
        short = re.fullmatch(r'/t/([A-Za-z0-9]+)/?', parsed.path)
        if short:
            return f'https://www.tiktok.com/t/{short[1]}/'
    elif host in ('vm.tiktok.com', 'vt.tiktok.com'):
        short = re.fullmatch(r'/([A-Za-z0-9]+)/?', parsed.path)
        if short:
            return f'https://{host}/{short[1]}/'
    else:
        try:
            return youtube_url(raw)
        except ValueError:
            pass
    raise ValueError('Paste an individual YouTube, TikTok, Instagram or X/Twitter video link. Profiles, playlists, Stories and live streams are not supported.')


def create_app(data_dir=None):
    app = Flask(__name__)
    root = Path(data_dir or os.environ.get('MEDIAHUB_DATA_DIR', '~/.local/share/mediahub')).expanduser().resolve()
    store = Store(root)
    secret = root / 'secret'
    try:
        with secret.open('x') as f:
            os.chmod(secret, 0o600)
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    app.secret_key = secret.read_text()
    app.config.update(MAX_CONTENT_LENGTH=8192, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict', SESSION_COOKIE_NAME='mediahub_session')
    app.extensions['store'] = store
    browser_check_lock = threading.Lock()
    preview_slots = threading.BoundedSemaphore(2)

    @app.before_request
    def protect():
        if request.host.split(':')[0] not in ('127.0.0.1', 'localhost'):
            abort(403)
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            token = request.headers.get('X-CSRF-Token', '')
            if not token or not hmac.compare_digest(token.encode(), session.get('csrf', '').encode()):
                abort(403)

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'"
        return response

    @app.get('/')
    def index():
        session.setdefault('csrf', secrets.token_hex(24))
        shared_url, shared_error = '', ''
        shared = '\n'.join(request.args.get(key, '') for key in ('url', 'text', 'title'))
        if shared.strip():
            try:
                shared_url = extract_shared_link(shared, media_url)
            except ValueError as exc:
                shared_error = str(exc)
        return render_template('index.html', library_tools=True, phone=on_phone(), browser_ready=all(browser_tools()), csrf=session['csrf'], shared_url=shared_url, shared_error=shared_error, admin_url=os.environ.get('MEDIAHUB_ADMIN_URL', 'http://127.0.0.1:8079'))

    @app.get('/manifest.webmanifest')
    def manifest():
        response = jsonify({
            'id': '/', 'name': 'Media Hub', 'short_name': 'Media Hub',
            'start_url': '/', 'scope': '/', 'display': 'standalone',
            'background_color': '#0b111d', 'theme_color': '#0b111d',
            'description': 'Save videos and audio from public web pages for offline playback.',
            'icons': [{'src': f'/static/icon-{size}.png', 'sizes': f'{size}x{size}', 'type': 'image/png', 'purpose': 'any maskable'} for size in (192, 512)],
            'share_target': {'action': '/', 'method': 'GET', 'params': {'url': 'url', 'text': 'text', 'title': 'title'}},
        })
        response.mimetype = 'application/manifest+json'
        return response

    @app.get('/service-worker.js')
    def service_worker():
        response = app.send_static_file('service-worker.js')
        response.headers['Service-Worker-Allowed'] = '/'
        return response

    @app.get('/health')
    def health():
        with store.connect() as db:
            db.execute('SELECT 1')
        worker = app.extensions.get('worker')
        downloading = bool(worker and worker.thread.is_alive())
        editor = app.extensions.get('editor')
        editing = bool(editor and editor.thread.is_alive())
        healthy = downloading and editing
        return jsonify(ok=healthy, service='mediahub', database='ready',
                       revision=app.config.get('RUNNING_REVISION', ''),
                       worker='running' if downloading else 'stopped',
                       editor_worker='running' if editing else 'stopped',
                       browser_playback=all(browser_tools()), ffmpeg=bool(shutil.which('ffmpeg')), node=bool(shutil.which('node'))), 200 if healthy else 503

    @app.get('/api/jobs')
    @app.post('/api/jobs/search')
    def jobs():
        try:
            limit = int(request.args.get('limit', '200'))
            if limit < 1 or limit > 5000:
                raise ValueError()
        except ValueError:
            return jsonify(error='History limit must be between 1 and 5000.'), 400
        # Keep title and URL searches out of request logs.
        filters = request.get_json(silent=True) if request.method == 'POST' else {}
        if (not isinstance(filters, dict) or not isinstance(filters.get('text', ''), str)
                or len(filters.get('text', '')) > 256
                or filters.get('media', 'all') not in ('all', 'video', 'audio')
                or filters.get('status', 'all') not in ('all', 'active', 'complete', 'failed')
                or filters.get('platform', 'all') not in ('all', 'YouTube', 'X/Twitter', 'Instagram', 'TikTok', 'web')):
            return jsonify(error='Choose valid Library filters.'), 400
        rows = store.list(limit + 1, singles=request.args.get('singles') == '1',
                          text=filters.get('text', '').strip(), media=filters.get('media', 'all'),
                          status=filters.get('status', 'all'), platform=filters.get('platform', 'all'))
        more = len(rows) > limit
        rows = rows[:limit]
        for job in rows:
            job['stage_label'] = STAGES.get(job['stage'], '')
            if request.args.get('sizes') == '1' and job['status'] == 'complete':
                path = ready_path(store, job)
                try:
                    job['file_bytes'] = path.stat().st_size if path else 0
                except OSError:
                    job['file_bytes'] = 0
        return jsonify(jobs=rows, more=more, series=store.batches(), cast=cast.status(),
                       free_bytes=shutil.disk_usage(root).free, **store.summary())

    @app.get('/api/diagnostics')
    @app.get('/api/jobs/<ident>/diagnostics')
    def diagnostics(ident=None):
        job = store.get(ident) if ident else None
        if ident and (not re.fullmatch(r'[a-f0-9]{32}', ident) or not job):
            abort(404)
        workers = {name: bool(app.extensions.get(name) and app.extensions[name].thread.is_alive())
                   for name in ('worker', 'editor')}
        text = report(store, job, workers)
        filename = f'mediahub-{ident[:8] if ident else "setup"}-diagnostics.txt'
        if request.args.get('download') == '1':
            response = app.response_class(text, mimetype='text/plain')
            response.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
            return response
        return jsonify(report=text, filename=filename)

    @app.post('/api/diagnostics/browser-check')
    def browser_check():
        if not browser_check_lock.acquire(blocking=False):
            return jsonify(error='A browser setup check is already running.'), 409
        try:
            return jsonify(check_browser(root))
        finally:
            browser_check_lock.release()

    @app.post('/api/queue')
    def queue():
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or type(body.get('paused')) is not bool:
            return jsonify(error='Choose pause or resume.'), 400
        store.pause(body['paused'])
        return jsonify(store.summary())

    @app.post('/api/queue/parallel')
    def parallel():
        body = request.get_json(silent=True)
        try:
            store.set_parallel(body.get('parallel') if isinstance(body, dict) else None)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(store.summary())

    @app.post('/api/jobs')
    def add():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error='Expected a JSON object.'), 400
        try:
            url = extract_shared_link(body.get('url'), media_url)
            kind = body.get('kind', 'video')
            quality = str(body.get('quality', '720'))
            choices = {'video': {'360', '480', '720', '1080'}, 'audio': {'128', '192', '320'}}
            if kind not in choices or quality not in choices[kind]:
                raise ValueError('Choose a valid format and quality.')
            backups = entries_from([{'url':url,'backups':body.get('backups',[])}], media_url)[0]['backups']
            return jsonify(store.add(url, kind, quality, body.get('mode', 'auto'), backups)), 201
        except (ValueError, TypeError) as exc:
            return jsonify(error=str(exc)), 400

    @app.post('/api/jobs/<ident>/cancel')
    def cancel(ident):
        if not store.get(ident):
            abort(404)
        with store.connect() as db:
            db.execute("UPDATE jobs SET status=CASE WHEN status='queued' THEN 'cancelled' ELSE 'cancelling' END WHERE id=? AND status IN ('queued','downloading','processing')", (ident,))
        return jsonify(store.get(ident))

    @app.post('/api/jobs/<ident>/retry')
    def retry(ident):
        job = store.get(ident)
        if not job:
            abort(404)
        if job['status'] not in ('failed', 'cancelled'):
            return jsonify(error='Only failed or cancelled downloads can be retried.'), 409
        try:
            backups = json.loads(job.get('backups') or '[]')
            if job.get('batch_id'):
                store.change_source(ident, job['url'], backups, job['mode'])
                return jsonify(store.get(ident)), 201
            return jsonify(store.add(job['url'], job['kind'], job['quality'], job['mode'], backups)), 201
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

    @app.get('/api/jobs/<ident>/file')
    def file(ident):
        job = store.get(ident)
        path = ready_path(store, job)
        if path is None:
            abort(404)
        return send_file(path, as_attachment=request.args.get('play') != '1', download_name=path.name, conditional=True)

    @app.get('/api/jobs/<ident>/subtitles/<int:index>.vtt')
    def preview_subtitles(ident, index):
        """Expose one saved MP4 text stream to the browser's native CC menu."""
        job = store.get(ident)
        path = ready_path(store, job)
        if path is None or job['kind'] != 'video' or not 0 <= index < job['subtitle_count']:
            abort(404)
        if not preview_slots.acquire(blocking=False):
            abort(503)
        try:
            # Keep conversion local and bounded. A browser normally requests
            # only the default track and any others explicitly selected.
            limit = 8 * 1024**2
            with tempfile.TemporaryFile() as output:
                subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file',
                                '-f', 'mov', '-i', str(path), '-map', f'0:s:{index}', '-fs', str(limit),
                                '-f', 'webvtt', 'pipe:1'], stdout=output, stderr=subprocess.DEVNULL,
                               check=True, timeout=20)
                if output.tell() >= limit:
                    abort(413)
                output.seek(0)
                body = output.read(limit)
        except (OSError, subprocess.SubprocessError):
            abort(422)
        finally:
            preview_slots.release()
        if not body.startswith(b'WEBVTT') or b'-->' not in body:
            abort(422)
        return app.response_class(body, mimetype='text/vtt')

    from .anime_search import install_anime
    install_anime(app, store)
    install_series(app, store, media_url)
    install_vlc(app, store)
    cast = install_cast(app, store)
    install_collections(app, store, cast)
    install_editor(app, root)
    return app
