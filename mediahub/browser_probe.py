"""Find clear media presented during ordinary, anonymous Chromium playback."""
import base64
import json
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .browser_network import public_proxy
from .links import public_page

INSPECT = Path(__file__).with_name('player_inspect.js').read_text()
RECORD = Path(__file__).with_name('record_player.js').read_text()
BLOB_LIMIT = 32 * 1024**2
NO_SOURCE = 'Browser found no reusable video.'
NEED_BROWSER = 'Browser playback needs Chromium and ChromeDriver.'
ACCESS = 'This player requires login or a subscription.'
DRM = 'This player uses DRM.'


def browser_tools():
    binary = next((path for name in ('google-chrome', 'chromium-browser', 'chromium')
                   if (path := shutil.which(name))), None)
    return binary, shutil.which('chromedriver')


class Driver:
    def __init__(self, port):
        self.url = f'http://127.0.0.1:{port}/session'
        self.http = requests.Session()
        self.http.trust_env = False

    def call(self, path, data=None, method='POST'):
        timeout = 30 if self.url.endswith('/session') and path == '' else 10
        reply = self.http.request(method, self.url + path, json=data, timeout=timeout)
        value = reply.json()['value']
        if not reply.ok:
            if path == '':
                detail = value.get('message', '').splitlines()
                if detail:
                    print('Browser startup: ' + detail[0][:300], file=sys.stderr, flush=True)
            raise RuntimeError(value.get('error', 'Browser command failed'))
        return value

    def script(self, script, *args):
        return self.call('/execute/sync', {'script': script, 'args': args})

    def cdp(self, cmd, **params):
        return self.call('/goog/cdp/execute', {'cmd': cmd, 'params': params})


@contextmanager
def browser_session(binary, executable, proxy, scratch):
    # ChromeDriver binds an OS-assigned loopback port. Chromium's control
    # channel uses a pipe. ChromeDriver allocates a fresh profile per session.
    log = scratch / 'driver.log'
    with log.open('wb') as output:
        process = subprocess.Popen([executable, '--port=0'], stdout=output, stderr=subprocess.STDOUT)
    driver = None
    try:
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and process.poll() is None:
            match = re.search(rb'started successfully on port (\d+)', log.read_bytes())
            if match:
                break
            time.sleep(.05)
        else:
            raise ValueError('Browser playback could not start ChromeDriver.')
        driver = Driver(int(match[1]))
        args = ['--headless', '--remote-debugging-pipe', '--disable-dev-shm-usage',
                '--disable-background-networking', '--disable-quic', '--disable-extensions',
                '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
                '--proxy-bypass-list=<-loopback>', f'--proxy-server=socks5://127.0.0.1:{proxy}',
                '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
                '--mute-audio']
        caps = {'pageLoadStrategy': 'none', 'goog:loggingPrefs': {'performance': 'ALL'},
                'goog:chromeOptions': {'binary': binary, 'args': args}}
        result = driver.call('', {'capabilities': {'alwaysMatch': caps}})
        driver.url += '/' + result['sessionId']
        driver.call('/timeouts', {'script': 4000, 'pageLoad': 8000})
        driver.cdp('Browser.setDownloadBehavior', behavior='deny')
        driver.cdp('Page.addScriptToEvaluateOnNewDocument', source=
                   "document.addEventListener('encrypted',()=>{window.__mediaHubEncrypted=true},true)")
        yield driver
    finally:
        if driver:
            if not driver.url.endswith('/session'):
                with suppress(Exception):
                    driver.call('', method='DELETE')
            driver.http.close()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def network_sources(driver, sources, requests_by_url):
    for item in driver.call('/se/log', {'type': 'performance'}):
        event = json.loads(item['message'])['message']
        p = event['params']
        if event['method'] == 'Network.requestWillBeSent':
            req = p['request']
            ref = req['headers'].get('Referer', '')
            if req['method'] == 'GET':
                requests_by_url[req['url']] = (p.get('documentURL', ''), ref)
        if event['method'] != 'Network.responseReceived':
            continue
        res = p['response']
        status = int(res['status'])
        kind = p.get('type')
        if kind in ('Document', 'Media') and status in (401, 402, 403):
            raise ValueError(ACCESS)
        if status not in (200, 206):
            continue
        url = res['url']
        if not url.startswith(('http://', 'https://')):
            continue
        mime = res['mimeType'].lower().split(';')[0]
        path = urlsplit(url).path.lower()
        manifest = 'mpegurl' in mime or mime == 'application/dash+xml' or path.endswith(('.m3u8', '.mpd'))
        if manifest:
            sources[url] = 0
        elif kind == 'Media' and mime.startswith(('video/', 'audio/')) and mime not in (
                'video/mp2t', 'video/iso.segment', 'audio/iso.segment') and not path.endswith(('.ts', '.m4s')):
            sources[url] = 2


def load_blob(driver, video):
    # File-backed blobs and inline data can be complete videos. MediaSource
    # object URLs have no Blob body and are left to the manifest route.
    reply = driver.call('/execute/async', {'script': """
        const [video, limit, done] = arguments, src = video.currentSrc || video.src;
        if (src.startsWith('data:') && src.length > limit * 1.4) return done(0);
        fetch(src).then(r=>r.blob()).then(b=>{
          if (!b.size || b.size>limit) return done(0);
          window.__mediaHubFile=b; done(b.size);
        }).catch(()=>done(0));
    """, 'args': [video, BLOB_LIMIT]})
    return reply if isinstance(reply, int) and 0 < reply <= BLOB_LIMIT else 0


def write_blob(driver, size, scratch):
    with (scratch / 'browser-media').open('wb') as output:
        for start in range(0, size, 128 * 1024):
            end = min(start + 128 * 1024, size)
            chunk = driver.call('/execute/async', {'script': """
                const [a,b,done]=arguments, reader=new FileReader();
                reader.onload=()=>done(reader.result.split(',')[1]); reader.onerror=()=>done('');
                reader.readAsDataURL(window.__mediaHubFile.slice(a,b));
            """, 'args': [start, end]})
            data = base64.b64decode(chunk, validate=True)
            if len(data) != end - start:
                raise ValueError('Browser returned an incomplete video.')
            output.write(data)


def record_playback(driver, video, duration, scratch):
    if not driver.script(RECORD, video, BLOB_LIMIT):
        raise ValueError(NO_SOURCE)
    print('RECORDING:', file=sys.stderr, flush=True)
    deadline = time.monotonic() + duration + 15
    while time.monotonic() < deadline:
        state = driver.script('return window.__mediaHubRecording')
        if not state or state['error']:
            raise ValueError(DRM if state and state['error'] == 'drm' else NO_SOURCE)
        if state['ready']:
            final = driver.script(INSPECT)
            if final['locked'] or final['encrypted']:
                raise ValueError(ACCESS if final['locked'] else DRM)
            if 0 < state['size'] <= BLOB_LIMIT:
                write_blob(driver, state['size'], scratch)
                return
            break
        time.sleep(.4)
    raise ValueError(NO_SOURCE)


def switch_frame(driver, path):
    driver.call('/frame', {'id': None})
    for frame in path:
        driver.call('/frame', {'id': frame})


def inspect_frames(driver):
    paths = [()]
    frames = []
    for path in paths:
        try:
            switch_frame(driver, path)
            state = driver.script(INSPECT)
        except RuntimeError as exc:
            if str(exc) in ('stale element reference', 'no such frame', 'no such element'):
                continue
            raise
        if state['locked'] or state['encrypted']:
            raise ValueError(ACCESS if state['locked'] else DRM)
        frames.append((path, state))
        if len(path) < 2:
            paths.extend(path + (f,) for f in state['frames'][:max(0, 8 - len(paths))])
    return frames


def press_play(driver, state):
    if not state['button']:
        driver.script('arguments[0].play().catch(()=>{})', state['video'])
        return
    ident = state['button']['element-6066-11e4-a52e-4f735466cecf']
    try:
        driver.call(f'/element/{ident}/click', {})
    except RuntimeError as exc:
        if str(exc) not in ('element click intercepted', 'stale element reference', 'element not interactable'):
            raise


def discover(driver, url, scratch):
    driver.call('/url', {'url': public_page(url)})
    sources, requests_by_url, played, tested_blobs = {}, {}, set(), set()
    deadline = time.monotonic() + 15
    first_seen = None
    playable_since = None
    while time.monotonic() < deadline:
        network_sources(driver, sources, requests_by_url)
        frames = inspect_frames(driver)
        # Prefer a visible video to a button. Only operate one player per job.
        players = [(path, s) for path, s in frames if s['video']]
        if not players:
            players = [(path, s) for path, s in frames if s['button']]
        if players:
            path, state = players[0]
            switch_frame(driver, path)
            if state['live']:
                # An MSE player can briefly report Infinity before loading its VOD duration.
                time.sleep(.25)
                continue
            title = frames[0][1]['title'] or state['title']
            if state['url'] not in played:
                press_play(driver, state)
                played.add(state['url'])
            visible_docs = {state['url'], frames[0][1]['url']}
            candidates = {u: rank for u, rank in sources.items()
                          if requests_by_url.get(u, ('', ''))[0] in visible_docs}
            src = state['src']
            if (state['loaded'] and len(src) <= 8000 and src.startswith(('https://', 'http://'))
                    and not urlsplit(src).path.lower().endswith(('.ts', '.m4s'))):
                candidates.setdefault(src, 1)
            if src.startswith(('blob:', 'data:video/', 'data:audio/')) and src not in tested_blobs:
                tested_blobs.add(src)
                size = load_blob(driver, state['video'])
                if size:
                    write_blob(driver, size, scratch)
                    inspect_frames(driver)
                    return {'title': title, 'source': 'blob'}
            if candidates:
                first_seen = first_seen or time.monotonic()
                if time.monotonic() - first_seen >= 1:
                    choice = min(candidates, key=candidates.get)
                    referer = requests_by_url.get(choice, ('', ''))[1]
                    return {'title': title, 'source': choice, 'referer': referer}
            elif state['duration']:
                playable_since = playable_since or time.monotonic()
                if time.monotonic() - playable_since >= 2:
                    record_playback(driver, state['video'], state['duration'], scratch)
                    inspect_frames(driver)
                    return {'title': title, 'source': 'blob'}
        time.sleep(.25)
    raise ValueError(NO_SOURCE)


def probe(url, scratch):
    binary, executable = browser_tools()
    if not binary or not executable:
        raise ValueError(NEED_BROWSER)
    print(f'Browser playback using {binary} and {executable}.', file=sys.stderr, flush=True)
    with public_proxy(urlsplit(url).port) as port, browser_session(binary, executable, port, scratch) as driver:
        return discover(driver, url, scratch)


if __name__ == '__main__':
    def stop(*_):
        raise SystemExit(1)
    signal.signal(signal.SIGTERM, stop)
    try:
        print(json.dumps(probe(sys.argv[1], Path(sys.argv[2]))), flush=True)
    except (OSError, RuntimeError, requests.RequestException, ValueError) as error:
        if isinstance(error, ValueError):
            reason = str(error)
        else:
            print(f'Browser diagnostic: {type(error).__name__}: {error}', file=sys.stderr, flush=True)
            reason = 'Browser playback could not start or finish.'
        print(json.dumps({'error': reason}), flush=True)
        sys.exit(1)
