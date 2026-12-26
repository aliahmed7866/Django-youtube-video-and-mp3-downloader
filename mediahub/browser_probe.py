"""Find clear media presented during ordinary, anonymous Chromium playback."""
import base64
import json
import os
from http.cookiejar import Cookie, MozillaCookieJar
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager, suppress, redirect_stdout
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .browser_network import public_proxy, public_proxy_server
from .links import public_page
from .phone import browser_slot
from .diagnostics import STAGES, binary_version, browser_tools, emit, read_log

INSPECT = Path(__file__).with_name('player_inspect.js').read_text()
GUARD = Path(__file__).with_name('player_guard.js').read_text()
CLEAR_OVERLAY = Path(__file__).with_name('player_clear_overlay.js').read_text()
RECORD = Path(__file__).with_name('record_player.js').read_text()
BLOB_LIMIT = 32 * 1024**2
NO_SOURCE = 'Browser found no reusable video.'
NEED_BROWSER = 'Browser playback needs Chromium and ChromeDriver.'
ACCESS = 'This player requires login or a subscription.'
DRM = 'This player uses DRM.'


class Driver:
    def __init__(self, port):
        self.url = f'http://127.0.0.1:{port}/session'
        self.http = requests.Session()
        self.http.trust_env = False
        self.stage = 'browser_start'
        self.network_failures = set()
        self.request_details = {}

    def call(self, path, data=None, method='POST', timeout=None):
        timeout = timeout or (30 if self.url.endswith('/session') and path == '' else 10)
        try:
            reply = self.http.request(method, self.url + path, json=data, timeout=timeout)
        except requests.Timeout as exc:
            raise ValueError(f'Browser command timed out after {timeout}s during {STAGES.get(self.stage, self.stage)} ({path or "create session"}).') from exc
        value = reply.json()['value']
        if not reply.ok:
            detail = value.get('message', '').splitlines()
            emit(self.stage, f'Browser command {path or "create session"}: {value.get("error")}. ' + '\n'.join(detail[:4])[:1600])
            raise RuntimeError(value.get('error', 'Browser command failed'))
        return value

    def script(self, script, *args):
        return self.call('/execute/sync', {'script': script, 'args': args})

    def cdp(self, cmd, **params):
        return self.call('/goog/cdp/execute', {'cmd': cmd, 'params': params})


@contextmanager
def browser_session(binary, executable, proxy, scratch):
    with browser_slot(), _session(binary, executable, proxy, scratch) as driver:
        yield driver


@contextmanager
def _session(binary, executable, proxy, scratch):
    # ChromeDriver binds an OS-assigned loopback port. Chromium's control
    # channel uses a pipe. ChromeDriver allocates a fresh profile per session.
    log = scratch / 'driver.log'
    chrome_log = scratch / 'chrome.log'
    failed = False
    emit('browser_start', 'Starting ChromeDriver (6s limit), then Chromium (30s limit).')
    def launch_driver():
        with log.open('wb') as output:
            return subprocess.Popen([executable, '--port=0'], stdout=output, stderr=subprocess.STDOUT,
                                    env={**os.environ, 'CHROME_LOG_FILE': str(chrome_log)})

    process = launch_driver()
    driver = None
    try:
        deadline = time.monotonic() + 6
        retried = False
        while time.monotonic() < deadline:
            if process.poll() is not None:
                # One new OS-assigned port on early exit, before any browser
                # session or site request. Both launches share the original limit.
                if retried:
                    raise ValueError('Browser playback could not start ChromeDriver.')
                emit('browser_start', f'ChromeDriver exited ({process.returncode}) before startup. Retrying once.')
                emit('browser_log', read_log(log)[-1200:])
                retried = True
                process = launch_driver()
                continue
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
        emit('browser_start', 'Chromium session ready; popup and download guards installed.')
        yield driver
    except BaseException:
        failed = True
        raise
    finally:
        if driver:
            if not driver.url.endswith('/session'):
                with suppress(Exception):
                    driver.call('', method='DELETE', timeout=3)
            driver.http.close()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        if failed:
            for name in (log, chrome_log):
                if name.exists():
                    emit('browser_log', f'{name.name} (last lines):\n' + '\n'.join(read_log(name).splitlines()[-25:]))


def network_sources(driver, sources, requests_by_url, denied, all_document_errors=False):
    for item in driver.call('/se/log', {'type': 'performance'}):
        event = json.loads(item['message'])['message']
        p = event['params']
        if event['method'] == 'Network.loadingFailed':
            error = p.get('errorText', 'unknown network error')
            detail = driver.request_details.pop(p.get('requestId'), {})
            key = (error, detail.get('host', 'unknown'), p.get('type', 'unknown'))
            if not p.get('canceled') and key not in driver.network_failures and len(driver.network_failures) < 16:
                driver.network_failures.add(key)
                emit(driver.stage, f'Browser network failure: {error}; request type={key[2]}; host={key[1]}; frame={detail.get("frame", "unknown")}.')
        if event['method'] == 'Network.requestWillBeSent':
            req = p['request']
            driver.request_details[p['requestId']] = {'host': urlsplit(req['url']).hostname or 'inline',
                                                    'frame': p.get('frameId', 'unknown')}
            if len(driver.request_details) > 512:
                driver.request_details.pop(next(iter(driver.request_details)))
            ref = req['headers'].get('Referer', '')
            if req['method'] == 'GET':
                requests_by_url[req['url']] = (p.get('documentURL', ''), ref)
        if event['method'] == 'Network.loadingFinished':
            driver.request_details.pop(p.get('requestId'), None)
        if event['method'] != 'Network.responseReceived':
            continue
        res = p['response']
        status = int(res['status'])
        kind = p.get('type')
        url = res['url']
        mime = res['mimeType'].lower().split(';')[0]
        path = urlsplit(url).path.lower()
        manifest = 'mpegurl' in mime or mime == 'application/dash+xml' or path.endswith(('.m3u8', '.mpd'))
        if ((kind in ('Document', 'Media') or manifest) and status in (401, 402, 403)
                or all_document_errors and kind == 'Document' and status >= 400):
            denied[res['url']] = status
        if (kind in ('Document', 'Media') or manifest) and status >= 400:
            emit(driver.stage, f'HTTP {status} for {res["url"]} ({kind}).')
        if status not in (200, 206):
            continue
        if not url.startswith(('http://', 'https://')):
            continue
        if manifest:
            sources[url] = (0, time.monotonic())
        elif kind == 'Media' and mime.startswith(('video/', 'audio/')) and mime not in (
                'video/mp2t', 'video/iso.segment', 'audio/iso.segment') and not path.endswith(('.ts', '.m4s')):
            sources[url] = (2, time.monotonic())


def frame_manifest_sources(state, requests_by_url, denied, eligible_after):
    """Supplement CDP with completed requests in this player's own document."""
    candidates = {}
    now = time.monotonic()
    for item in state.get('manifests', []):
        url = item['url']
        if item['status'] not in (0, 200, 206) or url in denied or now - item['age'] < eligible_after:
            continue
        try:
            public_page(url)
        except ValueError:
            continue
        candidates[url] = 0
        requests_by_url.setdefault(url, (state['url'], state['url']))
    return candidates


def frame_subtitle_candidates(state, eligible_after):
    """Copy only the selected player's current public caption metadata."""
    if not state.get('video') or any(state.get(flag) for flag in ('advertising', 'locked', 'encrypted', 'challenge')):
        return []
    candidates, seen = [], set()
    now = time.monotonic()
    for item in state.get('subtitles', [])[:24]:
        if not isinstance(item, dict):
            continue
        if item.get('source') == 'resource':
            age = item.get('age')
            if (not isinstance(age, (int, float)) or not 0 <= age <= 30 or now - age < eligible_after
                    or item.get('status') not in (0, 200, 206)):
                continue
        try:
            url = public_page(item.get('url', ''))
        except (TypeError, ValueError):
            continue
        if url in seen:
            continue
        seen.add(url)
        candidates.append({'url': url, 'language': str(item.get('language') or '')[:80],
                           'label': str(item.get('label') or '')[:120], 'default': bool(item.get('default')),
                           'ext': str(item.get('ext') or '')[:16]})
    return candidates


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
    driver.stage = 'record'
    emit('record', f'Recording seekable player, duration={duration:.1f}s; limit=300s/32 MB.')
    deadline = time.monotonic() + duration + 15
    heartbeat = 0
    while time.monotonic() < deadline:
        if close_popups(driver, main_window):
            switch_frame(driver, frame_path)
        player = driver.script(INSPECT)
        if player['locked'] or player['encrypted'] or player['advertising']:
            raise ValueError(ACCESS if player['locked'] else DRM if player['encrypted'] else NO_SOURCE)
        state = driver.script('return window.__mediaHubRecording')
        if time.monotonic() - heartbeat >= 5:
            emit('record', 'Recording is active.')
            heartbeat = time.monotonic()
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


def clear_frame_overlays(driver, path, target, point):
    """Hit-test the actual control point in every ancestor, including OOPIFs."""
    if not path:
        return
    position = driver.script('''const r=arguments[0].getBoundingClientRect();return {
      x:Math.floor((Math.max(0,r.left)+Math.min(innerWidth,r.right))/2)+arguments[1].x,
      y:Math.floor((Math.max(0,r.top)+Math.min(innerHeight,r.bottom))/2)+arguments[1].y};''', target, point)
    try:
        for depth in reversed(range(len(path))):
            switch_frame(driver, path[:depth])
            parent = driver.script(INSPECT)
            if parent['locked']:
                raise ValueError(ACCESS)
            if parent.get('challenge'):
                raise ValueError('The site is showing a browser verification or CAPTCHA page.')
            if parent['encrypted']:
                raise ValueError(DRM)
            position = driver.script('''const f=arguments[0], p=arguments[1], r=f.getBoundingClientRect();
              return {x:r.left+(f.clientLeft+p.x)*r.width/f.offsetWidth,
                      y:r.top+(f.clientTop+p.y)*r.height/f.offsetHeight};''', path[depth], position)
            overlay = driver.script(CLEAR_OVERLAY, path[depth], position)
            if overlay['cleared']:
                emit('player', f'Cleared {overlay["cleared"]} overlay(s) above the player iframe; ancestor depth={depth}.')
            if overlay.get('point') is None:
                emit('player', f'The player iframe is covered on its parent page; ancestor depth={depth}; covering={overlay["covering"] or "outside viewport"}.')
                return 'element click intercepted'
            driver.script('window.__mediaHubBlockPopups?.(); window.__mediaHubPlayerActive = true')
    finally:
        switch_frame(driver, path)


def press_play(driver, state, frame_path=()):
    control = state.get('skip') if state.get('advertising') else (
        state['button'] if not state.get('loaded') else None)
    target = control or state['video']
    if not target:
        return
    # A click-catcher can be inserted while WebDriver scrolls or hit-tests.
    # Inspect again after an intercepted click, with at most one immediate retry.
    for attempt in range(2):
        try:
            overlay = driver.script(CLEAR_OVERLAY, target)
            if overlay['cleared']:
                emit('player', f'Cleared {overlay["cleared"]} overlay(s) covering the player control; '
                     f'empty transparent layers={overlay["blank"]}.')
            point = overlay.get('point')
            if point is None:
                return 'element click intercepted'
            error = clear_frame_overlays(driver, frame_path, target, point)
            if error:
                return error
            driver.script('window.__mediaHubBlockPopups?.(); window.__mediaHubPlayerActive = true')
            if state['video'] and not state.get('advertising'):
                driver.script('arguments[0].play().catch(()=>{})', state['video'])
            if not control:
                return
            ident = control['element-6066-11e4-a52e-4f735466cecf']
            if point and (point['x'] or point['y']):
                emit('player', 'Player artwork covers the centre; clicking an exposed part of the same Play control.')
                try:
                    driver.call('/actions', {'actions': [{'type': 'pointer', 'id': 'player',
                        'parameters': {'pointerType': 'mouse'}, 'actions': [
                            {'type': 'pointerMove', 'duration': 0, 'origin': control, **point},
                            {'type': 'pointerDown', 'button': 0}, {'type': 'pointerUp', 'button': 0}]}]})
                finally:
                    driver.call('/actions', method='DELETE')
            else:
                driver.call(f'/element/{ident}/click', {})
            return None
        except RuntimeError as exc:
            error = str(exc)
            if error not in ('element click intercepted', 'stale element reference', 'no such frame', 'no such element', 'element not interactable', 'move target out of bounds'):
                raise
            if error != 'element click intercepted' or attempt:
                return error


def choose_server(driver, state, server, frame_path=()):
    if server.get('kind') != 'select':
        return press_play(driver, {**state, 'video': None, 'loaded': False,
                                  'button': server['element'], 'advertising': False}, frame_path)
    try:
        driver.script('window.__mediaHubBlockPopups?.(); window.__mediaHubPlayerActive = true')
        overlay = driver.script(CLEAR_OVERLAY, server['select'])
        if overlay['cleared']:
            emit('player', f'Cleared {overlay["cleared"]} overlay(s) covering the server selector.')
        if overlay.get('point') is None:
            emit('player', 'Another element is covering the server selector; leaving it unchanged.')
            return 'element click intercepted'
        error = clear_frame_overlays(driver, frame_path, server['select'], overlay['point'])
        if error:
            return error
        ident = server['element']['element-6066-11e4-a52e-4f735466cecf']
        driver.call(f'/element/{ident}/click', {})
    except RuntimeError as exc:
        if str(exc) not in ('stale element reference', 'no such frame', 'element not interactable', 'no such element', 'element click intercepted'):
            raise
        return str(exc)


@contextmanager
def server_navigation(driver, player_path, server_path):
    """Let a known server control replace only its active child player lineage."""
    lineage = []
    if player_path[:len(server_path)] == server_path:
        lineage = [player_path[:depth] for depth in range(len(server_path) + 1, len(player_path) + 1)]
    try:
        for path in lineage:
            switch_frame(driver, path)
            driver.script('window.__mediaHubServerSwitchUntil = performance.now() + 2000')
        switch_frame(driver, server_path)
        yield
    finally:
        # The one-use allowance expires itself after two seconds. Keeping it
        # until then also permits server controls that navigate asynchronously.
        try:
            switch_frame(driver, server_path)
        except (RuntimeError, ValueError, requests.RequestException):
            # A nested control can replace its own containing iframe. The next
            # discovery iteration will reacquire that frame from the top page.
            switch_frame(driver, [])


def discover(driver, url, scratch, select=None, *, wait_for_subtitles=True):
    driver.stage = 'page'
    emit('page', f'Opening {url}; player discovery limit=35s.')
    main_window = driver.call('/window', method='GET')
    driver.call('/url', {'url': public_page(url)})
    sources, requests_by_url, played, tested_blobs, denied = {}, {}, {}, set(), {}
    deadline = time.monotonic() + 35
    first_seen = None
    playable_since = None
    candidate_key = None
    caption_deadline = None
    eligible_after = 0
    switched = set()
    server_attempts = 0
    server_wait = time.monotonic()
    started_player = False
    last_summary, summary_at = None, 0
    frame_summaries = set()
    last_play_error = None
    seen_player = seen_video = False
    unrecordable_blob = False
    rejected = set()
    while time.monotonic() < deadline:
        candidate_pending = False
        close_popups(driver, main_window)
        checked_at = time.monotonic()
        network_sources(driver, sources, requests_by_url, denied)
        frames = inspect_frames(driver)
        if not frames:
            time.sleep(.25)
            continue
        root = frames[0][1]
        for path, state in frames:
            switched.update((state['url'], key) for key in state.get('activeServers', []))
            info = (len(path), urlsplit(state['url']).hostname or 'inline/error', state.get('ready', 'unknown'),
                    state.get('browserError', False), bool(state['video']), bool(state['button']), len(state['servers']),
                    state.get('playerKind', 'unknown'), state.get('controlCount', 0), state.get('mediaError', 0),
                    state.get('sourceKind', 'none'), state.get('readyState', 0), state.get('mediaDuration'), len(state.get('manifests', [])))
            if info not in frame_summaries and len(frame_summaries) < 48:
                frame_summaries.add(info)
                emit(driver.stage, f'Frame depth={info[0]}; host={info[1]}; ready={info[2]}; browser error={info[3]}; video={info[4]}; Play={info[5]}; alternative servers={info[6]}; player kind={info[7]}; controls={info[8]}; media error={info[9]}; source kind={info[10]}; media ready={info[11]}; duration={info[12]}; frame manifests={info[13]}.')
        if root.get('challenge'):
            raise ValueError('The site is showing a browser verification or CAPTCHA page. Browser playback cannot continue automatically.')
        if root['locked']:
            raise ValueError(ACCESS)
        if root['url'] in denied:
            raise ValueError(f'The page request was rejected (HTTP {denied[root["url"]]}).')
        # Prefer a visible video to a button. Only operate one player per job.
        players = sorted(((path, s) for path, s in frames if s['video']),
                         key=lambda entry: (entry[1]['loaded'], entry[1]['area']), reverse=True)
        if not players:
            players = [(path, s) for path, s in frames if s['button']]
        seen_player = seen_player or bool(players)
        seen_video = seen_video or any(s['video'] for _, s in frames)
        if root['url'].startswith(('http:', 'https:')):
            driver.stage = 'player'
        summary = (len(frames), sum(bool(s['video']) for _, s in frames),
                   sum(bool(s['button']) for _, s in frames), len(sources),
                   bool(players and players[0][1]['loaded']), bool(players and players[0][1]['advertising']),
                   sum(s.get('blocked', 0) for _, s in frames), sum(len(s['servers']) for _, s in frames),
                   sum(s.get('overlays', 0) for _, s in frames))
        if summary != last_summary or time.monotonic() - summary_at >= 5:
            emit(driver.stage, f'Frames={summary[0]}; video players={summary[1]}; Play controls={summary[2]}; media candidates={summary[3]}; loaded={summary[4]}; ad playing={summary[5]}; blocked popups/redirects={summary[6]}; alternative servers={summary[7]}; overlays cleared={summary[8]}; {max(0, deadline-time.monotonic()):.0f}s left.')
            summary_at, last_summary = time.monotonic(), summary
        if players:
            path, state = players[0]
            if state.get('challenge'):
                raise ValueError('The player is showing a browser verification or CAPTCHA page. Browser playback cannot continue automatically.')
            if state['locked']:
                raise ValueError(ACCESS)
            if state['url'] in denied:
                raise ValueError(f'The player page request was rejected (HTTP {denied[state["url"]]}).')
            if state['src'] in denied and not state['advertising']:
                raise ValueError(f'Media request rejected (HTTP {denied[state["src"]]}).')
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
                emit('player', f'Player attempt {tries + 1}; nested depth={len(path)}; skip ad={bool(state["skip"])}.')
                last_play_error = press_play(driver, state, path)
                played[state['url']] = (tries + 1, time.monotonic())
                # Page and iframe startup can take seconds on a busy phone.
                # Give each server one window from the first successful Play.
                if not started_player and not last_play_error and not state['advertising']:
                    started_player = True
                    server_wait = time.monotonic()
            if state['advertising']:
                eligible_after = time.monotonic()
                sources.clear()
                first_seen = playable_since = candidate_key = caption_deadline = None
                time.sleep(.25)
                continue
            candidates = {u: rank for u, (rank, seen) in sources.items()
                          if u not in denied and seen >= eligible_after and requests_by_url.get(u, ('', ''))[0] == state['url']}
            frame_candidates = frame_manifest_sources(state, requests_by_url, denied, eligible_after)
            candidates.update(frame_candidates)
            src = state['src']
            if (state['loaded'] and len(src) <= 8000 and src.startswith(('https://', 'http://'))
                    and not urlsplit(src).path.lower().endswith(('.ts', '.m4s'))):
                candidates.setdefault(src, 1)
            candidates = {u: rank for u, rank in candidates.items() if u not in rejected}
            is_blob = src.startswith(('blob:', 'data:video/', 'data:audio/')) and src not in tested_blobs
            if candidates:
                choice = min(candidates, key=candidates.get)
                if choice != candidate_key:
                    candidate_key, first_seen = choice, time.monotonic()
            captions = frame_subtitle_candidates(state, eligible_after)
            # A SUB control may be in the outer document while JW is still
            # populating a child frame. Resample the current player only. This
            # overlaps the usual two-second wait and never extends discovery.
            if (wait_for_subtitles and (candidates or is_blob or state['duration'])
                    and not any(re.match(r'^(?:en|eng)(?:[-_]|$)', c['language'], re.I) for c in captions)
                    and any(s.get('subtitleHint') and path[:len(p)] == p for p, s in frames)):
                if caption_deadline is None:
                    caption_deadline = min(deadline - 1, time.monotonic() + 5)
                    emit('subtitles', 'Checking the selected player for late captions (up to 5s).')
                if time.monotonic() < caption_deadline:
                    time.sleep(.25)
                    continue
            if is_blob:
                tested_blobs.add(src)
                size = load_blob(driver, state['video'])
                if size:
                    emit('download', f'Saving complete browser media ({size} bytes).')
                    write_blob(driver, size, scratch)
                    inspect_frames(driver)
                    switch_frame(driver, path)
                    result = {'title': title, 'source': 'blob', 'subtitle_candidates': captions}
                    return select(result) if select else result
            if state.get('readyState', 0) >= 2 and state.get('sourceKind') in ('blob', 'stream') and not candidates and not state['duration']:
                unrecordable_blob = True
            if candidates:
                candidate_pending = True
                if time.monotonic() - first_seen >= 2:
                    referer = requests_by_url.get(choice, ('', ''))[1] or state['url']
                    if choice in frame_candidates:
                        emit('download', 'Manifest found in the player frame resource history.')
                    emit('download', f'Player source selected: {choice}')
                    result = {'title': title, 'source': choice, 'referer': referer, 'manifest': candidates[choice] == 0,
                              'subtitle_candidates': captions}
                    if select is None:
                        return result
                    from .browser_transfer import InvalidManifestError
                    started = time.monotonic()
                    try:
                        return select(result)
                    except InvalidManifestError as exc:
                        rejected.add(choice)
                        emit('player', f'Skipping invalid manifest candidate {len(rejected)}/6: {exc}')
                        if len(rejected) >= 6:
                            raise InvalidManifestError('No valid media manifest after 6 rejected candidates. Try another episode source.') from None
                        first_seen = candidate_key = playable_since = None
                    finally:
                        # Discovery time excludes transfer work. All candidates share
                        # one transport deadline/byte budget and the outer process cap.
                        deadline += time.monotonic() - started
                    continue
            elif state['duration']:
                first_seen = candidate_key = None
                playable_since = playable_since or time.monotonic()
                if time.monotonic() - playable_since >= 2:
                    record_playback(driver, state['video'], state['duration'], scratch, main_window, path)
                    inspect_frames(driver)
                    switch_frame(driver, path)
                    result = {'title': title, 'source': 'blob', 'subtitle_candidates': captions}
                    return select(result) if select else result
            else:
                first_seen = candidate_key = playable_since = None
        else:
            first_seen = candidate_key = playable_since = None
        # A slow frame scan can cross the switch threshold just as media
        # arrives. Only switch on a sample taken after the full wait.
        if not candidate_pending and checked_at - server_wait >= 7 and server_attempts < 3:
            alternatives = [(path, s, server) for path, s in frames for server in s['servers']
                            if (s['url'], server.get('key', server['label'])) not in switched
                            and not (s['locked'] or s.get('challenge') or s['encrypted'] or s['url'] in denied)]
            if alternatives:
                path, state, server = alternatives[0]
                server_attempts += 1
                emit('player', f'Trying alternative server {server_attempts}/3; control={server.get("kind", "button")}; nested depth={len(path)}.')
                eligible_after = time.monotonic()
                with server_navigation(driver, players[0][0] if players else [], path):
                    error = choose_server(driver, state, server, path)
                if error:
                    emit('player', f'Server selection did not complete: {error}.')
                switched.add((state['url'], server.get('key', server['label'])))
                last_play_error = None
                sources.clear()
                first_seen = playable_since = candidate_key = caption_deadline = None
                server_wait = time.monotonic()
                started_player = False
        time.sleep(.25)
    if rejected:
        from .browser_transfer import InvalidManifestError
        raise InvalidManifestError(f'No valid media manifest after rejecting {len(rejected)} candidate(s) and trying {server_attempts} alternative servers. Try another episode source.')
    if last_play_error == 'element click intercepted':
        raise ValueError('Browser could not activate Play: another element kept covering the control. '
                         'No recognised removable overlay cleared the obstruction. See Diagnostics.')
    if not seen_player:
        raise ValueError(NO_SOURCE + f' No recognised player controls during discovery; tried {server_attempts} alternative servers. See frame kinds in Diagnostics.')
    if not seen_video:
        raise ValueError(NO_SOURCE + f' Player controls were found, but no video appeared; tried {server_attempts} alternative servers. See Diagnostics.')
    if unrecordable_blob:
        raise ValueError(NO_SOURCE + ' A browser-only stream loaded without a reusable manifest or complete media file. Automatic recording is limited to finite clips of 300 seconds and 32 MB. Try another server or import a screen recording.')
    raise ValueError(NO_SOURCE + ' Player discovery timed out after 35 seconds. See the frame/player counts in Diagnostics.')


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


def probe(url, scratch, kind=None, quality=None):
    binary, executable = browser_tools()
    if not binary or not executable:
        raise ValueError(NEED_BROWSER)
    emit('browser_start', f'Browser: {binary}; {binary_version(binary)}. Driver: {executable}; {binary_version(executable)}.')
    with public_proxy_server(urlsplit(url).port) as proxy, browser_session(binary, executable, proxy.server_address[1], scratch) as driver:
        transport = None

        def selected(result):
            nonlocal transport
            if not kind:
                return result
            from .browser_transfer import BrowserTransport, download_manifest, download_player_subtitles
            from .public_download import MAX_BYTES
            candidates = result.pop('subtitle_candidates', [])
            if kind != 'video':
                candidates = []
            else:
                emit('subtitles', f'Selected player advertised {len(candidates)} subtitle track URL(s).')
            tracks, report = [], {}
            if transport is None and (result.get('manifest') or candidates):
                proxy.allow_media_transfer(MAX_BYTES)
                if result.get('manifest'):
                    transport = BrowserTransport(driver)
            with redirect_stdout(sys.stderr):
                if result.get('manifest'):
                    paths = download_manifest(driver, result['source'], kind, quality, scratch, transport=transport,
                                              subtitle_tracks=tracks, subtitle_candidates=candidates, subtitle_report=report)
                    result = {'title': result['title'], 'source': 'files', 'paths': [str(p.relative_to(scratch)) for p in paths]}
                elif candidates:
                    tracks = download_player_subtitles(driver, candidates, scratch, transport=transport, subtitle_report=report)
            result['subtitles'] = [{**track, 'path': str(Path(track['path']).relative_to(scratch))} for track in tracks]
            result['subtitle_report'] = report
            return result

        try:
            result = discover(driver, url, scratch, select=selected if kind else None,
                              wait_for_subtitles=kind == 'video')
            if result['source'] != 'files':
                save_browser_session(driver, result, scratch)
            return result
        finally:
            if transport is not None:
                transport.close()


def check(scratch):
    binary, executable = browser_tools()
    if not binary or not executable:
        raise ValueError(NEED_BROWSER)
    emit('browser_start', f'Browser: {binary_version(binary)}; driver: {binary_version(executable)}.')
    with public_proxy() as port, browser_session(binary, executable, port, scratch) as driver:
        driver.call('/url', {'url': 'data:text/html,<title>Media Hub setup check</title>'})
        if driver.script('return 6 * 7') != 42:
            raise ValueError('Browser page scripting failed.')
    return {'ok': True, 'message': 'Browser started and page scripting passed.'}


if __name__ == '__main__':
    def stop(*_):
        raise SystemExit(1)
    signal.signal(signal.SIGTERM, stop)
    try:
        result = check(Path(sys.argv[2])) if sys.argv[1] == '--check' else probe(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:5])
        print(json.dumps(result), flush=True)
    except (OSError, RuntimeError, requests.RequestException, ValueError) as error:
        if isinstance(error, ValueError):
            reason = str(error)
        else:
            emit('browser_error', f'{type(error).__name__}: {error}')
            reason = 'Browser playback could not start or finish.'
        print(json.dumps({'error': reason}), flush=True)
        sys.exit(1)
