import functools
import json
import shutil
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from mediahub.app import create_app, media_url
from mediahub.links import extract_shared_link
from mediahub.public_download import PublicYoutubeDL, check_connect
from mediahub.worker import Worker, command, friendly_error
from termux.share import destination


def test_web_links_preserve_query_and_share_without_queuing(tmp_path):
    link = 'https://media.example.org/watch?id=abc%2Fq&signature=xyz!'
    assert media_url(link) == extract_shared_link(link, media_url) == link
    assert extract_shared_link('Watch (https://example.org/watch_(demo)).', media_url).endswith('watch_(demo)')
    app = create_app(tmp_path)
    client = app.test_client()
    assert b'signature=xyz!' in client.get('/', query_string={'url': link}).data
    assert client.get('/api/jobs').json['total'] == 0
    env = tmp_path / 'env'
    env.write_text('MEDIAHUB_PORT=8083')
    assert parse_qs(urlsplit(destination(link, env)).query)['url'] == [link]
    with client.session_transaction() as session:
        headers = {'X-CSRF-Token': session['csrf']}
    data = {'url': link, 'kind': 'video', 'quality': '720'}
    assert client.post('/api/jobs', json=data, headers=headers).json['url'] == link
    assert client.post('/api/jobs', json=data, headers=headers).status_code == 400


@pytest.mark.parametrize('url', ['file:///tmp/clip', 'http://127.0.0.1/', 'http://[::1]/',
                                 'http://router.local/', 'https://example.org:bad/x',
                                 'http://user:pass@example.org/x', 'http://localhost/', 'http://192.168.1.1/'])
def test_nonpublic_links(url):
    with pytest.raises(ValueError):
        media_url(url)


def test_worker_checks_resolved_destinations():
    check_connect(('8.8.8.8', 443))
    with pytest.raises(PermissionError):
        check_connect(('127.0.0.1', 80))
    with pytest.raises(PermissionError):
        check_connect(('::ffff:192.168.1.1', 443, 0, 0))


def test_access_and_live_classifications():
    with PublicYoutubeDL({'quiet': True}) as ydl:
        for props in ({'availability': 'subscriber_only'}, {'availability': 'needs_auth'}, {'is_live': True}):
            with pytest.raises(ValueError):
                ydl.process_ie_result(props)
    assert 'DRM' in friendly_error('ERROR: This video is DRM protected')
    assert 'player' in friendly_error('ERROR: Unsupported URL: https://site.org/post')


@pytest.fixture(scope='module')
def site(tmp_path_factory):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg required for media integration')
    root = tmp_path_factory.mktemp('website')
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=s=800x450:r=8',
                    '-f', 'lavfi', '-i', 'sine=frequency=330', '-t', '1', '-c:v', 'libx264',
                    '-c:a', 'aac', str(root / 'clip.mp4')], check=True)
    for format_name, name, options in [('hls', 'clip.m3u8', ['-hls_playlist_type', 'vod']),
                                       ('dash', 'clip.mpd', [])]:
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', str(root / 'clip.mp4'),
                        '-c', 'copy', '-f', format_name, *options, str(root / name)], check=True)
    (root / 'article.html').write_text('<title>Field notes</title><video controls src="/clip.mp4"></video>')
    (root / 'iframe.html').write_text('<title>Report</title><iframe title="Video player" src="article.html"></iframe>')
    (root / 'two.html').write_text('<title>Two clips</title><video src="clip.mp4"></video><video src="missing.mp4"></video>')
    (root / 'no-video.html').write_text('<html><title>Text only</title><p>No player here</p></html>')
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path in ('/sign-in', '/subscription'):
                self.send_error(401 if self.path == '/sign-in' else 402)
            else:
                super().do_GET()

    server = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Handler, directory=root))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize(('page', 'kind'), [('article.html', 'video'), ('clip.mp4', 'audio'),
                                             ('clip.m3u8', 'video'), ('clip.mpd', 'video'),
                                             ('two.html', 'video'), ('iframe.html', 'video'), ('no-video.html', 'video'),
                                             ('sign-in', 'video'), ('subscription', 'video')])
def test_page_to_playable_download(site, tmp_path, monkeypatch, page, kind):
    # Route a reserved fixture hostname to the test server in this child only.
    # All extractor, format-selection, download, conversion and queue code is real.
    script = """
import socket, sys
from mediahub import public_download as dl
lookup = socket.getaddrinfo
port = int(sys.argv.pop(1))
socket.getaddrinfo = lambda h, p, *a, **kw: lookup('127.0.0.1', port, *a, **kw) if h == 'media.example.org' else lookup(h, p, *a, **kw)
guard = dl.check_connect
dl.check_connect = lambda addr: None if addr[:2] == ('127.0.0.1', port) else guard(addr)
dl.main(*sys.argv[1:])
"""
    def fixture_command(job, directory):
        args = command(job, directory)
        assert args[2] == 'mediahub.public_download'
        return [sys.executable, '-c', script, str(site), *args[3:]]
    monkeypatch.setattr('mediahub.worker.command', fixture_command)
    app = create_app(tmp_path)
    client = app.test_client()
    client.get('/')
    with client.session_transaction() as session:
        headers = {'X-CSRF-Token': session['csrf']}
    response = client.post('/api/jobs', headers=headers, json={
        'url': f'Watch this http://media.example.org/{page}',
        'kind': kind, 'quality': '360' if kind == 'video' else '128'})
    assert response.status_code == 201
    store = app.extensions['store']
    job = store.claim()
    if page in ('no-video.html', 'sign-in', 'subscription'):
        with pytest.raises(RuntimeError) as error:
            Worker(store).download(job)
        hint = 'No video or recognised Play control' if page == 'no-video.html' else 'permission'
        assert hint in friendly_error(str(error.value))
        return
    Worker(store).download(job)
    saved = store.get(job['id'])
    assert saved['status'] == 'complete'
    path = tmp_path / saved['filename']
    assert path.suffix == ('.mp4' if kind == 'video' else '.mp3')
    response = client.get(f"/api/jobs/{job['id']}/file?play=1", headers={'Range': 'bytes=0-15'})
    assert response.status_code == 206 and len(response.data) == 16
    probe = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(path)])
    streams = json.loads(probe)['streams']
    if kind == 'video':
        assert [(s['codec_name'], s.get('height')) for s in streams] == [('h264', 360), ('aac', None)]
    else:
        assert [s['codec_name'] for s in streams] == ['mp3']
