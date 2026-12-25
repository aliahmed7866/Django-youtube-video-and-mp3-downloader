import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from yt_dlp import parse_options

from mediahub import browser_transfer
from mediahub.public_download import fetch
from mediahub.store import Store
from mediahub.worker import Worker, command
from test_anime import anime_ui, controls_driver
from test_anime_ui import wait
from test_auto_retry import until
from test_series import client, create


def test_speed_setting_is_validated_and_persistent(client):
    http, headers, store = client
    path = '/api/queue/parallel'
    assert http.get('/api/jobs').json['parallel_downloads'] == 2
    assert http.post(path, json={'parallel':1}).status_code == 403
    for bad in (True, 0, '1', 4, None, 1.5):
        assert http.post(path, headers=headers, json={'parallel':bad}).status_code == 400
    store.pause(True)
    assert http.post(path, headers=headers, json={'parallel':3}).json['paused']
    assert Store(store.root).summary()['parallel_downloads'] == 3


def test_live_pool_resizes_and_leaves_collection_order_intact(client, monkeypatch):
    _, _, store = client
    batch, _ = create(client, count=5)
    worker = Worker(store)
    started = set()
    gates = {i:threading.Event() for i in range(1, 6)}
    def download(job, directory):
        started.add(job['position'])
        if not gates[job['position']].wait(12):
            raise RuntimeError('Gate timed out')
        store.update(job['id'], status='complete')
    monkeypatch.setattr(worker, '_download', download)
    worker.start()
    try:
        until(lambda: len(started) >= 2)
        assert started == {1, 2}
        assert store.summary()['counts'] == {'downloading':2, 'queued':3}
        store.set_parallel(3)
        until(lambda: len(started) >= 3)
        assert started == {1, 2, 3}
        store.set_parallel(1)
        for n in (3,2):
            gates[n].set()
        until(lambda: store.summary()['counts'].get('complete') == 2)
        assert started == {1,2,3}
        gates[1].set()
        until(lambda: 4 in started)
        assert store.summary()['counts'] == {'downloading':1, 'queued':1, 'complete':3}
        for n in (4,5):
            gates[n].set()
        until(lambda: store.summary()['counts'] == {'complete':5})
        assert [row['position'] for row in store.batch_jobs(batch)] == [1,2,3,4,5]
    finally:
        worker.stop.set()
        for gate in gates.values():
            gate.set()
        worker.thread.join(5)
    assert not worker.thread.is_alive()


def test_social_downloader_uses_native_fragment_options(tmp_path):
    for kind, quality in [('video','720'), ('audio','192')]:
        cmd = command(dict(kind=kind,quality=quality,url='https://youtu.be/abcdefghijk'),tmp_path)
        args = cmd[4:] if kind == 'video' else cmd[3:]
        opts = parse_options(args).ydl_opts
        assert opts['concurrent_fragment_downloads'] == 4
        assert opts['fragment_retries'] == 3
        assert not opts['skip_unavailable_fragments']


def test_stalled_transfer_stops_showing_old_speed(tmp_path):
    store = Store(tmp_path)
    job = store.add('https://example.org/test', 'video', '720')
    store.claim()
    store.update(job['id'], stage='download', speed_bps=1500000)
    assert store.summary()['speed_bps'] == 1500000
    with store.connect() as db:
        db.execute('UPDATE jobs SET speed_at=speed_at-15')
    assert store.summary()['speed_bps'] == store.get(job['id'])['speed_bps'] == 0


def test_parallel_hls_segments_join_in_original_order(tmp_path):
    segments = [bytes([i])*32_768 for i in range(8)]
    playlist = ('#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n' +
                ''.join(f'#EXTINF:4,\n{i}.ts\n' for i in range(len(segments))) +
                '#EXT-X-ENDLIST\n').encode()
    lock = threading.Lock()
    parallel = threading.Event()
    active = peak = 0

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            nonlocal peak, active
            if self.path == '/video.m3u8':
                data, mime = playlist, 'application/vnd.apple.mpegurl'
            else:
                idx = int(self.path[1:].split('.')[0])
                data, mime = segments[idx], 'video/mp2t'
                with lock:
                    active += 1
                    peak = max(peak, active)
                    if active == 4:
                        parallel.set()
                parallel.wait(3)
                if idx == 0:
                    time.sleep(.05)
                with lock:
                    active -= 1
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/video.m3u8'
            _, paths = fetch(url, 'video', '720', tmp_path)
            assert peak == 4
            assert paths[0].read_bytes() == b''.join(segments)
        finally:
            server.shutdown()
            thread.join()


def test_browser_fetch_batches_small_packets_without_losing_bytes(controls_driver):
    driver = controls_driver
    # A local stream with packets smaller than the WebDriver transfer size.
    driver.script("""
        let i = 0;
        const stream = new ReadableStream({pull(c) {
          if (i === 110) return c.close();
          c.enqueue(new Uint8Array(5000).fill(i++));
        }});
        window.__mediaHubTransfers = new Map([['fixture', {reader:stream.getReader(),
             controller:new AbortController(),pending:new Uint8Array(0)}]]);
    """)
    transport = browser_transfer.BrowserTransport(driver)
    body = browser_transfer.BrowserBody(transport, 'fixture')
    try:
        assert body.read(15) + body.read() == b''.join(bytes([i])*5000 for i in range(110))
        assert transport.received == 550000
    finally:
        transport.close()


def test_mobile_speed_ui_and_retry_status(anime_ui):
    driver, url, store = anime_ui
    driver.cdp('Emulation.setDeviceMetricsOverride', width=320,height=760,deviceScaleFactor=1,mobile=True)
    driver.call('/url', {'url':url+'#download-speed'})
    wait(driver, "typeof refresh==='function' && $('#download-speed').open")
    driver.script("""
        $('#parallel-downloads').value='3';
        $('#parallel-downloads').dispatchEvent(new Event('change'));
    """)
    wait(driver, "$('#parallel-status').textContent.includes('Saved')")
    assert store.summary()['parallel_downloads'] == 3
    for index in range(3):
        store.add(f'https://media.example.org/video-{index}', 'video', '720')
        job = store.claim()
        if index < 2:
            store.update(job['id'], stage='download', speed_bps=6250000)
        else:
            store.fail_attempt(job['id'], 'network', [0])
    driver.script("showView('library');refresh()")
    wait(driver, "$('#queue-summary').textContent.includes('100.0 Mbps')")
    assert driver.script("return $('#queue-summary').textContent.includes('12.5 MB/s')")
    assert driver.script("return $('#jobs').textContent.includes('Retry 1 of 3')")
    assert driver.script("return document.documentElement.scrollWidth<=innerWidth")
