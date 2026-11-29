"""Find clear media presented during ordinary, anonymous Chromium playback."""
import base64
import json
from http.cookiejar import Cookie, MozillaCookieJar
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
GUARD = Path(__file__).with_name('player_guard.js').read_text()
CLEAR_OVERLAY = Path(__file__).with_name('player_clear_overlay.js').read_text()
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
                '--mute-audio', '--disable-notifications']
        caps = {'pageLoadStrategy': 'none', 'unhandledPromptBehavior': 'dismiss', 'goog:loggingPrefs': {'performance': 'ALL'},
                'goog:chromeOptions': {'binary': binary, 'args': args,
                                       'excludeSwitches': ['disable-popup-blocking']}}
        result = driver.call('', {'capabilities': {'alwaysMatch': caps}})
        driver.url += '/' + result['sessionId']
        driver.call('/timeouts', {'script': 4000, 'pageLoad': 8000})
        driver.cdp('Browser.setDownloadBehavior', behavior='deny')
        driver.cdp('Page.addScriptToEvaluateOnNewDocument', source=GUARD)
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


def network_sources(driver, sources, requests_by_url, denied):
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
            denied.add(res['url'])
        if status not in (200, 206):
            continue
        url = res['url']
        if not url.startswith(('http://', 'https://')):
            continue
        mime = res['mimeType'].lower().split(';')[0]
        path = urlsplit(url).path.lower()
        manifest = 'mpegurl' in mime or mime == 'application/dash+xml' or path.endswith(('.m3u8', '.mpd'))
        if manifest:
            sources[url] = (0, time.monotonic())
        elif kind == 'Media' and mime.startswith(('video/', 'audio/')) and mime not in (
                'video/mp2t', 'video/iso.segment', 'audio/iso.segment') and not path.endswith(('.ts', '.m4s')):
            sources[url] = (2, time.monotonic())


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


def record_playback(driver, video, duration, scratch, main_window, frame_path):
    if not driver.script(RECORD, video, BLOB_LIMIT):
        raise ValueError(NO_SOURCE)
    print('RECORDING:', file=sys.stderr, flush=True)
    deadline = time.monotonic() + duration + 15
    while time.monotonic() < deadline:
        if close_popups(driver, main_window):
            switch_frame(driver, frame_path)
        player = driver.script(INSPECT)
        if player['locked'] or player['encrypted'] or player['advertising']:
            raise ValueError(ACCESS if player['locked'] else DRM if player['encrypted'] else NO_SOURCE)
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
        frames.append((path, state))
        if len(path) < 3:
            paths.extend(path + (f,) for f in state['frames'][:max(0, 16 - len(paths))])
    return frames


def close_popups(driver, main_window):
    handles = driver.call('/window/handles', method='GET')
    extras = [handle for handle in handles if handle != main_window]
    if not extras:
        return False
    for handle in extras:
        driver.call('/window', {'handle': handle})
        driver.call('/window', method='DELETE')
    driver.call('/window', {'handle': main_window})
    return True


def press_play(driver, state):
    driver.script('window.__mediaHubPlayerActive = true')
    # Start an existing element directly, so a page-wide click handler cannot
    # consume the gesture before the player receives it.
    if state['video'] and not state.get('advertising'):
        driver.script('arguments[0].play().catch(()=>{})', state['video'])
    control = state.get('skip') if state.get('advertising') else (
        state['button'] if not state.get('loaded') else None)
    if not control:
        return
    driver.script(CLEAR_OVERLAY, control)
    ident = control['element-6066-11e4-a52e-4f735466cecf']
    try:
        driver.call(f'/element/{ident}/click', {})
    except RuntimeError as exc:
        if str(exc) not in ('element click intercepted', 'stale element reference', 'element not interactable'):
            raise


def discover(driver, url, scratch):
    main_window = driver.call('/window', method='GET')
    driver.call('/url', {'url': public_page(url)})
    sources, requests_by_url, played, tested_blobs, denied = {}, {}, {}, set(), set()
    deadline = time.monotonic() + 35
    first_seen = None
    playable_since = None
    candidate_key = None
    eligible_after = 0
    switched = set()
    server_wait = time.monotonic()
    while time.monotonic() < deadline:
        close_popups(driver, main_window)
        network_sources(driver, sources, requests_by_url, denied)
        frames = inspect_frames(driver)
        if not frames:
            time.sleep(.25)
            continue
        root = frames[0][1]
        if root['locked'] or root['url'] in denied:
            raise ValueError(ACCESS)
        # Prefer a visible video to a button. Only operate one player per job.
        players = sorted(((path, s) for path, s in frames if s['video']),
                         key=lambda entry: (entry[1]['loaded'], entry[1]['area']), reverse=True)
        if not players:
            players = [(path, s) for path, s in frames if s['button']]
        if players:
            path, state = players[0]
            if state['locked'] or state['url'] in denied or (state['src'] in denied and not state['advertising']):
                raise ValueError(ACCESS)
            if state['encrypted']:
                raise ValueError(DRM)
            switch_frame(driver, path)
            if state['live']:
                # An MSE player can briefly report Infinity before loading its VOD duration.
                time.sleep(.25)
                continue
            title = frames[0][1]['title'] or state['title']
            tries, last = played.get(state['url'], (0, 0))
            can_attempt = state['skip'] if state['advertising'] else not state['playing']
            if can_attempt and tries < 5 and time.monotonic() - last >= 1:
                print(f'Player attempt {tries + 1}.', file=sys.stderr, flush=True)
                press_play(driver, state)
                played[state['url']] = (tries + 1, time.monotonic())
            if state['advertising']:
                eligible_after = time.monotonic()
                sources.clear()
                first_seen = playable_since = candidate_key = None
                time.sleep(.25)
                continue
            candidates = {u: rank for u, (rank, seen) in sources.items()
                          if seen >= eligible_after and requests_by_url.get(u, ('', ''))[0] == state['url']}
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
                choice = min(candidates, key=candidates.get)
                if choice != candidate_key:
                    candidate_key, first_seen = choice, time.monotonic()
                if time.monotonic() - first_seen >= 2:
                    referer = requests_by_url.get(choice, ('', ''))[1] or state['url']
                    return {'title': title, 'source': choice, 'referer': referer}
            elif state['duration']:
                playable_since = playable_since or time.monotonic()
                if time.monotonic() - playable_since >= 2:
                    record_playback(driver, state['video'], state['duration'], scratch, main_window, path)
                    inspect_frames(driver)
                    return {'title': title, 'source': 'blob'}
        if time.monotonic() - server_wait >= 7 and len(switched) < 3:
            alternatives = [(path, s, server) for path, s in frames for server in s['servers']
                            if (s['url'], server['label']) not in switched]
            if alternatives:
                path, state, server = alternatives[0]
                switch_frame(driver, path)
                press_play(driver, {**state, 'video': None, 'loaded': False,
                                    'button': server['element'], 'advertising': False})
                switched.add((state['url'], server['label']))
                sources.clear()
                first_seen = playable_since = candidate_key = None
                eligible_after = server_wait = time.monotonic()
        time.sleep(.25)
    raise ValueError(NO_SOURCE)


def save_browser_session(driver, result, scratch):
    if result['source'] == 'blob':
        return
    result['user_agent'] = driver.script('return navigator.userAgent')
    urls = [public_page(result['source'])]
    if result.get('referer'):
        urls.append(public_page(result['referer']))
    cookies = driver.cdp('Network.getCookies', urls=urls)['cookies']
    jar = MozillaCookieJar(str(scratch / 'browser-cookies.txt'))
    for item in cookies:
        expires = None if item.get('session') else int(item['expires'])
        jar.set_cookie(Cookie(0, item['name'], item['value'], None, False, item['domain'],
                              item['domain'].startswith('.'), item['domain'].startswith('.'),
                              item['path'], True, item['secure'], expires, expires is None, None, None, {}))
    jar.save(ignore_discard=True, ignore_expires=True)
    Path(jar.filename).chmod(0o600)


def probe(url, scratch):
    binary, executable = browser_tools()
    if not binary or not executable:
        raise ValueError(NEED_BROWSER)
    print(f'Browser playback using {binary} and {executable}.', file=sys.stderr, flush=True)
    with public_proxy(urlsplit(url).port) as port, browser_session(binary, executable, port, scratch) as driver:
        result = discover(driver, url, scratch)
        save_browser_session(driver, result, scratch)
        return result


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
