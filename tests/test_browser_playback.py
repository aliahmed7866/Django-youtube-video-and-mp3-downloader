import array
import base64
import hashlib
import json
import os
import shlex
import shutil
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from mediahub import browser_probe
from mediahub.browser_network import dial_public
from mediahub.worker import command, friendly_error, social_source_missing
from mediahub.app import create_app
from mediahub.store import Store

ROOT = Path(__file__).resolve().parents[1]


def test_browser_requires_public_network_addresses():
    with pytest.raises(OSError, match='Private network'):
        dial_public('127.0.0.1', 80)


def test_missing_browser_reports_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_probe, 'browser_tools', lambda: (None, None))
    with pytest.raises(ValueError) as err:
        browser_probe.probe('https://media.example.org/watch', tmp_path)
    assert 'Enable browser playback in Termux' in friendly_error(str(err.value))


def test_named_sites_only_retry_missing_source(tmp_path):
    assert social_source_missing('ERROR: [twitter] 123: There is no video in this tweet')
    assert not social_source_missing('ERROR: [twitter] 123: Sign in to see this post')
    assert not social_source_missing('ERROR: HTTP Error 403: Forbidden')
    args = command({'kind': 'audio', 'quality': '128', 'url': 'https://x.com/i/web/status/123'}, tmp_path, 'browser')
    assert args[2] == 'mediahub.public_download' and args[-1] == 'browser'


def test_browser_mode_survives_existing_database_and_retry(tmp_path):
    import sqlite3
    with sqlite3.connect(tmp_path / 'jobs.sqlite3') as db:
        db.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY,url TEXT,kind TEXT,quality TEXT,status TEXT,progress REAL DEFAULT 0,title TEXT DEFAULT '',filename TEXT DEFAULT '',error TEXT DEFAULT '',created REAL)")
        db.execute("INSERT INTO jobs(id,url,kind,quality,status,created) VALUES ('old','https://media.example.org/old','video','720','queued',1)")
    app = create_app(tmp_path)
    store = app.extensions['store']
    assert store.get('old')['mode'] == 'auto'
    client = app.test_client()
    client.get('/')
    with client.session_transaction() as session:
        headers = {'X-CSRF-Token': session['csrf']}
    body = {'url':'https://media.example.org/episode','kind':'video','quality':'720','mode':'browser'}
    response = client.post('/api/jobs', json=body, headers=headers)
    assert response.status_code == 201 and response.json['mode'] == 'browser'
    job = response.json
    assert command(job, tmp_path)[-1] == 'browser'
    store.update(job['id'], status='failed')
    retry = client.post(f"/api/jobs/{job['id']}/retry", headers=headers)
    assert retry.json['mode'] == 'browser'
    assert Store(tmp_path).get(retry.json['id'])['mode'] == 'browser'
    body['mode'] = 'invalid'
    assert client.post('/api/jobs', json=body, headers=headers).status_code == 400


@pytest.fixture(scope='module')
def player_site(tmp_path_factory):
    if not all(browser_probe.browser_tools()):
        pytest.skip('Matching Chromium and ChromeDriver required for playback integration')
    root = tmp_path_factory.mktemp('players')
    # Full Chrome requires secure navigation to public origins. Trust only the
    # short-lived test key in this fixture's browser and HTTPS downloader.
    key, cert = root / 'test.key', root / 'test.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=media.example.org', '-addext', 'subjectAltName=DNS:media.example.org,DNS:www.blogger.com',
                    '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
    pubkey = subprocess.check_output(['openssl', 'pkey', '-in', str(key), '-pubout', '-outform', 'DER'])
    pin = base64.b64encode(hashlib.sha256(pubkey).digest()).decode()
    binary, _ = browser_probe.browser_tools()
    wrapper = root / 'google-chrome'
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(binary)} --ignore-certificate-errors-spki-list={pin} "$@"\n')
    wrapper.chmod(0o700)
    video = root / 'v.webm'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=128x72:r=8',
                    '-f', 'lavfi', '-i', 'sine=frequency=420', '-t', '1', '-c:v', 'libvpx',
                    '-c:a', 'libvorbis', str(video)], check=True)
    clip = video.read_bytes()
    advert = root / 'advert.webm'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video), '-vf', 'scale=64:36',
                    '-c:v', 'libvpx', '-c:a', 'copy', str(advert)], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video), '-c:v', 'libx264', '-c:a', 'aac',
                    '-f', 'hls', '-hls_playlist_type', 'vod', str(root / 'stream.m3u8')], check=True)
    (root / 'dash').mkdir()
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video), '-c:v', 'libx264', '-c:a', 'aac',
                    '-f', 'dash', str(root / 'dash' / 'manifest.mpd')], check=True)
    scripts = {
        'lazy': "v.src='/stream'; v.play()",
        'blob': "v.src=URL.createObjectURL(await (await fetch('/bytes')).blob()); v.play()",
        'record': """const m=new MediaSource();v.src=URL.createObjectURL(m);
          await new Promise(r=>m.addEventListener('sourceopen',r,{once:true}));
          const b=m.addSourceBuffer('video/webm; codecs="vp8,vorbis"');
          const data=await (await fetch('/bytes')).arrayBuffer();
          b.appendBuffer(data); await new Promise(r=>b.addEventListener('updateend',r,{once:true}));
          m.endOfStream(); v.play();""",
        'frame-manifest': """const m=new MediaSource();v.src=URL.createObjectURL(m);
          await new Promise(r=>m.addEventListener('sourceopen',r,{once:true}));
          const b=m.addSourceBuffer('video/webm; codecs="vp8,vorbis"');
          b.appendBuffer(await (await fetch('/bytes')).arrayBuffer());
          await new Promise(r=>b.addEventListener('updateend',r,{once:true}));
          m.duration=600;v.play();await (await fetch('/playlist.m3u8')).text();""",
        'manifest': "await (await fetch('/source-list')).text()",
        'drm': "v.dispatchEvent(new Event('encrypted', {bubbles:true}))",
        'popups': "window.open('/ad-landing'); window.open('/ad-landing'); v.src='/stream'; v.play()",
        'redirect': "location.href='/ad-landing'; v.src='/stream'; v.play()",
        'repeated': "window.clicks=(window.clicks||0)+1;window.open('/ad-landing');if(window.clicks<3)return;v.src='/stream';v.play()",
        'overlay': "v.src='/stream';v.play()",
        'adframe': "v.src='/stream';v.play()",
        'cookie': "document.cookie='visitor=public-demo; path=/; secure';v.src='/session-stream';v.play()",
        'pre_roll': "document.body.classList.add('vjs-ad-playing');v.src='/advert-stream';v.play();setTimeout(()=>{v.src='/stream';document.body.classList.remove('vjs-ad-playing');v.play()},3500)",
        'skip_ad': "document.body.classList.add('vjs-ad-playing');v.src='/advert-stream';v.play();setTimeout(()=>{const skip=document.createElement('button');skip.textContent='Skip ad';host.append(skip);skip.onclick=e=>{if(!e.isTrusted)return;skip.remove();document.body.classList.remove('vjs-ad-playing');v.src='/stream';v.play()}},5200)",
        'shadow': "v.remove();const box=host.attachShadow({mode:'open'});box.innerHTML='<video muted controls></video>';box.querySelector('video').src='/stream';box.querySelector('video').play()",
        'locked': "v.src='/stream'",
        'challenge': "v.src='/stream'",
    }
    scripts['long-stream'] = scripts['frame-manifest'].replace("await (await fetch('/playlist.m3u8')).text();", '')
    scripts['dash-manifest'] = scripts['frame-manifest'].replace("'/playlist.m3u8'", "'/dash/manifest.mpd'")
    scripts['invalid-manifest'] = scripts['frame-manifest'].replace("'/playlist.m3u8'", "'/not-hls.m3u8'")
    scripts['mixed-manifests'] = scripts['frame-manifest'].replace(
        "await (await fetch('/playlist.m3u8')).text();",
        "await (await fetch('/not-hls.m3u8')).text();await (await fetch('/playlist.m3u8')).text();")
    scripts['late-player'] = "if(window.started)return;window.started=true;await new Promise(r=>setTimeout(r,6000));v.src='/stream';v.play()"
    for case in ('normal', 'quality', 'cross', 'denied', 'cors', 'private'):
        scripts['session-' + case] = "document.cookie='visitor=browser-transfer;path=/;secure';" + scripts['frame-manifest'].replace(
            "'/playlist.m3u8'", f"'/session-media/{case}/master.m3u8'")
    hits = []
    browser_agents = set()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            hits.append(path)
            if path.startswith('/session-media/'):
                _, _, case, name = path.split('/')
                # Native Python handoff fails despite copied UA/cookies. The
                # original browser's ordinary fetch requests remain accepted.
                same_origin = self.headers.get('Host', '').startswith('media.example.org')
                if self.headers.get('Sec-Fetch-Mode') != 'cors' or (same_origin and 'visitor=browser-transfer' not in self.headers.get('Cookie', '')):
                    self.send_error(403)
                    return
                if name == 'master.m3u8':
                    base = 'https://www.blogger.com' if case in ('cross', 'cors') else ''
                    low = f'{base}/session-media/{case}/360.m3u8'
                    high = f'{base}/session-media/{case}/720.m3u8'
                    if case == 'private':
                        low = high = 'http://127.0.0.1/private-playlist.m3u8'
                    body = (f'#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=640x360\n{low}\n'
                            f'#EXT-X-STREAM-INF:BANDWIDTH=300000,RESOLUTION=1280x720\n{high}\n').encode()
                    mime = 'application/vnd.apple.mpegurl'
                elif case == 'denied':
                    self.send_error(403)
                    return
                elif name.endswith('.m3u8'):
                    body = (root / 'stream.m3u8').read_bytes().replace(b'stream0.ts', name.replace('.m3u8', '.ts').encode())
                    mime = 'application/vnd.apple.mpegurl'
                else:
                    body = (root / 'stream0.ts').read_bytes()
                    mime = 'video/mp2t'
                self.send_response(200)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(body)))
                if case == 'cross':
                    self.send_header('Access-Control-Allow-Origin', 'https://media.example.org')
                self.end_headers()
                self.wfile.write(body)
                return
            if path == '/video.g' and 'denied=1' in self.path:
                self.send_error(403)
                return
            if path in ('/code/cookie', '/recover-media.js'):
                browser_agents.add(self.headers.get('User-Agent'))
            if path in ('/gated','/ad-403'):
                self.send_error(403)
                return
            if path.startswith('/rejected-media-'):
                self.send_error(int(path.rsplit('-', 1)[1]))
                return
            if path == '/initial-redirect':
                self.send_response(302)
                self.send_header('Location','/lazy')
                self.end_headers()
                return
            if path == '/session-stream' and ('visitor=public-demo' not in self.headers.get('Cookie','') or '/cookie' not in self.headers.get('Referer','') or self.headers.get('User-Agent') not in browser_agents):
                self.send_error(403)
                return
            if path == '/recovered-stream' and ('visitor=public-demo' not in self.headers.get('Cookie', '') or '/transfer-403' not in self.headers.get('Referer', '') or self.headers.get('User-Agent') not in browser_agents):
                self.send_error(403)
                return
            if path.startswith('/dash/') and Path(path).name in {p.name for p in (root / 'dash').iterdir()}:
                body = (root / 'dash' / Path(path).name).read_bytes()
                mime = 'application/dash+xml' if path.endswith('.mpd') else 'video/iso.segment'
            elif path in ('/source-list', '/playlist.m3u8'):
                body = (root / 'stream.m3u8').read_bytes()
                mime = 'application/vnd.apple.mpegurl'
            elif path == '/stream0.ts':
                body = (root / 'stream0.ts').read_bytes()
                mime = 'video/mp2t'
            elif path.startswith('/transfer-'):
                status = int(path.split('-')[1])
                body = (f'<title>Recovered clip</title><video id=v muted controls preload="none" src="/rejected-media-{status}"></video>'
                        '<script src="/recover-media.js"></script>').encode()
                mime = 'text/html'
            elif path == '/recover-media.js':
                # The ordinary HTML extractor sees the rejected URL. A fresh public
                # browser session gets the current source and visitor cookie.
                body = b"document.cookie='visitor=public-demo; path=/; secure';v.src=location.pathname.endsWith('-refused')?'/rejected-media-403':'/recovered-stream';"
                mime = 'application/javascript'
            elif path == '/not-hls.m3u8':
                body = b'{"message":"The upstream response is not a media playlist","privateToken":"must-not-appear-in-log"}'
                mime = 'application/vnd.apple.mpegurl'
            elif path in ('/recover-manifest-server', '/recover-manifest-server-async', '/late-player-server'):
                frame = '/late-player' if path == '/late-player-server' else '/invalid-manifest'
                body = (f'<title>Episode</title><button data-server id=s>Server 2</button>'
                        f'<iframe id=f src="{frame}"></iframe><script src="/recover-manifest-server.js"></script>').encode()
                mime = 'text/html'
            elif path == '/recover-manifest-server.js':
                body = b"s.onclick=()=>{setTimeout(()=>{f.src='/frame-manifest'},location.pathname.endsWith('-async')?500:0);s.setAttribute('aria-selected','true')}"
                mime = 'application/javascript'
            elif path == '/servers':
                body=b'<title>Episode</title><button data-server id=s>Server 2</button><iframe id=f src="/empty-player"></iframe><script src="/servers.js"></script>'
                mime='text/html'
            elif path == '/servers.js':
                body=b"s.onclick=()=>{f.src='/lazy';s.setAttribute('aria-selected','true')}"
                mime='application/javascript'
            elif path == '/named-servers':
                body = b'''<title>Episode</title><div class="player-servers"><div id="servers-content">
                  <div class="server-item" data-server-name="HD-1" data-type="sub"><a class="btn active" href="javascript:;">HD-1</a></div>
                  <div class="server-item" id="dub" data-server-name="HD-1" data-type="dub"><a class="btn" href="javascript:;">HD-1</a></div>
                  <div class="server-item" id="sub" data-server-name="HD-2" data-type="sub"><a class="btn" href="javascript:;">HD-2</a></div>
                  </div></div><iframe id=f src="/empty-player"></iframe><script src="/named-servers.js"></script>'''
                mime = 'text/html'
            elif path == '/named-servers.js':
                body = b"dub.onclick=()=>{f.src='/wrong-language'};sub.onclick=()=>{f.src='/lazy';sub.querySelector('a').classList.add('active')}"
                mime = 'application/javascript'
            elif path in ('/theme-servers', '/select-servers'):
                choices = '''<div class="gov-multipart"><span class="gov-the-embed active" data-index="0">HD 1</span>
                  <span class="gov-the-embed" data-index="1">HD 2</span><span class="gov-the-embed" data-index="2">HD 3</span></div>'''
                if path == '/select-servers':
                    choices = '''<select class="mirror"><option value="">Select server</option>
                      <optgroup data-type="sub"><option value="one" selected>HD 1</option><option value="two">HD 2</option><option value="three">HD 3</option></optgroup>
                      <optgroup data-type="dub"><option value="dub">Dub HD 1</option></optgroup></select>'''
                body = ('<title>Episode</title>'+choices+'<iframe id=f src="/empty-player"></iframe><script src="/theme-servers.js"></script>').encode()
                mime = 'text/html'
            elif path == '/theme-servers.js':
                body = b'''const choose=n=>{f.src=n===2?'/blogger-frame':n===1?'/still-empty':n===0?'/revisited-server':'/wrong-language'};
                  document.querySelectorAll('.gov-the-embed').forEach((s,i)=>s.onclick=e=>{if(!e.isTrusted)return;
                    document.querySelector('.gov-the-embed.active')?.classList.remove('active');s.classList.add('active');choose(i)});
                  const select=document.querySelector('select.mirror');if(select)select.onchange=()=>choose(select.selectedIndex-1);'''
                mime = 'application/javascript'
            elif path == '/still-empty':
                body = b'<p>This server is temporarily unavailable.</p>'
                mime = 'text/html'
            elif path in ('/blogger-frame','/blogger-browser','/blogger-denied'):
                query = 'denied=1' if path == '/blogger-denied' else 'token=fixture'
                body = f'<title>Episode</title><iframe width="640" height="360" src="https://www.blogger.com/video.g?{query}"></iframe>'.encode()
                mime = 'text/html'
            elif path == '/video.g':
                # Current Blogger video.g markup: poster click creates the player.
                body = b'''<title>Blogger video player</title><style>main{width:500px;height:280px;background:#222}.ppVepb{width:50px;height:50px}</style>
                  <main class="iLXc1d" jsaction="click:VBI3xc"><div class="fWUOAc"></div><div class="ppVepb"></div></main><script src="/blogger.js"></script>'''
                mime = 'text/html'
            elif path == '/blogger.js':
                body = b'''document.querySelector('main').onclick=e=>{if(!e.isTrusted)return;
                  const v=document.createElement('video');v.muted=true;v.controls=true;document.querySelector('main').replaceWith(v);v.src='/stream';v.play()};'''
                mime = 'application/javascript'
            elif path in ('/ancestor-frame', '/ancestor-nested', '/ancestor-dialog', '/ancestor-partial-dialog'):
                embed = 'https://www.blogger.com/ancestor-inner' if path == '/ancestor-nested' else 'https://www.blogger.com/video.g?token=fixture'
                protected = 'role="dialog"' if 'dialog' in path else ''
                position = 'left:250px;top:140px;width:40px;height:40px' if 'partial' in path else 'inset:0'
                body = (f'<title>Outer overlay</title><iframe width="640" height="360" src="{embed}"></iframe>'
                        f'<div id=cover {protected} style="position:fixed;{position};z-index:2147483647;background:transparent"></div>'
                        '<script src="/ancestor-overlay.js"></script>').encode()
                mime = 'text/html'
            elif path == '/ancestor-inner':
                body = b'<iframe width="580" height="300" src="https://media.example.org/lazy"></iframe><div class="ad-overlay" style="position:fixed;inset:0;z-index:9999"></div>'
                mime = 'text/html'
            elif path == '/ancestor-overlay.js':
                body = b'''cover.onclick=()=>window.open('/ad-landing');let inserted=false;
                  new MutationObserver(()=>{if(inserted||cover.style.pointerEvents!=='none')return;inserted=true;
                    const next=cover.cloneNode();next.style.pointerEvents='auto';document.body.append(next);
                    next.onclick=()=>window.open('/ad-landing');}).observe(cover,{attributes:true});'''
                mime = 'application/javascript'
            elif path == '/frame-manifest-parent':
                body = b'<title>Frame manifest</title><iframe width="640" height="360" src="https://www.blogger.com/frame-manifest"></iframe>'
                mime = 'text/html'
            elif path == '/empty-player':
                body=b'<title>Empty</title><p>Try another server</p>'
                mime='text/html'
            elif path == '/delayed-browse':
                # During a real navigation the address and head are visible before
                # the first body byte arrives. ChromeDriver doesn't wait for load.
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write(b'<!DOCTYPE html><html><head><title>Browse</title>' + b' ' * 2048)
                self.wfile.flush()
                time.sleep(1.3)
                self.wfile.write(b"""</head><body><div id="main-content"><section class="block_area">
                  <h2>Search results for: Fullmetal alchemist</h2>
                  <div class="flw-item"><div class="film-poster">
                  <div class="tick-sub">51</div><div class="tick-dub">51</div>
                  <a href="/watch/fullmetal-alchemist" class="film-poster-ahref"></a></div>
                  <h3 class="film-name"><a href="/detail/fullmetal-alchemist">Fullmetal Alchemist</a></h3>
                  </div></section></div></body></html>""")
                return
            elif path == '/browse':
                body = b"""<div id="main-content"><section class="block_area">
                <h2>Search results for: Demo</h2><form action="/wrong"><input type="search" name="keyword"></form>
                <div class="flw-item"><div class="film-poster"><div class="tick-sub">12</div>
                <div class="tick-dub">8</div><a class="film-poster-ahref" href="/watch/demo"></a></div>
                <h3 class="film-name"><a href="/detail/demo">Demo</a></h3></div></section></div>"""
                mime = 'text/html'
            elif path=='/anime-not-found':
                self.send_response(404);self.end_headers();self.wfile.write(b'<main>Not Found</main>');return
            elif path in ('/anime-search','/anime-form','/anime-partial'):
                params = parse_qs(urlsplit(self.path).query)
                if path=='/anime-partial' and params.get('tr')==['dub']:
                    self.send_response(403);self.end_headers();self.wfile.write(b'Forbidden');return
                if path == '/anime-form' and params.get('q') != ['Demo']:
                    body = b'<main><form action="/anime-form"><input type="search" name="q" placeholder="Search anime"></form></main>'
                else:
                    track = params.get('tr',['sub'])[0]
                    body = ('<main><div class="postbody"><div class="listupd"><article class="bs">'
                            f'<a href="/series/demo-{track}" title="Demo"><span>{track}</span></a>'
                            '</article></div></div></main>').encode()
                mime='text/html'
            elif path == '/series-catalog':
                body = b'''<title>Demo Season 1</title><div class="episode-list">
                  <a href="/ep-10">Episode 10</a><a href="/ep-2">2</a><a href="/ep-1">Episode 1</a>
                  <a href="/ep-2">Episode 2 again</a><a href="/ep-2-half">Episode 2.5</a>
                  <a href="https://other.example.org/ep-99">Episode 99</a><a href="/ad-landing">Advertisement</a>
                  </div><form><a href="/ep-9">Episode 9</a></form>'''
                mime = 'text/html'
            elif path in ('/overlay-frame', '/overlay-reinserted', '/overlay-dialog', '/overlay-logo', '/challenge-frame'):
                player = '/challenge' if path == '/challenge-frame' else '/covered-player' + {
                    '/overlay-reinserted': '?repeat=1', '/overlay-dialog': '?dialog=1', '/overlay-logo':'?logo=1'}.get(path, '')
                body = f'<title>Covered player</title><iframe width="770" height="433" src="{player}"></iframe>'.encode()
                mime = 'text/html'
            elif path == '/covered-player':
                # Match the reported custom control and transparent full-frame
                # click-catcher, with no ad labels for the remover to rely on.
                body = b'''<title>Embedded clip</title><style>
                  media-play-button {position:fixed;left:45%;top:45%;width:70px;height:40px;display:block}
                  </style><media-play-button id=p role="button" aria-label="Play" tabindex="0">Play</media-play-button>
                  <div id=host></div><div id="dontfoid" znid="9526854" style="top:0;left:0;width:100%;height:100%;position:fixed;z-index:2147483647;background-color:transparent"></div>
                  <script src="/covered-player.js"></script>'''
                mime = 'text/html'
            elif path == '/covered-player.js':
                body = b'''const oldOpen=window.open;
                  Object.defineProperty(window, 'open', {value:(...args)=>oldOpen(...args), configurable:true, writable:true});
                  if(location.search.includes('dialog')){dontfoid.setAttribute('role','dialog');dontfoid.textContent='Confirm your preferences';}
                  if(location.search.includes('logo')){const logo=document.createElement('img');logo.alt='';logo.draggable=false;
                    logo.src='data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22/%3E';
                    logo.style='position:fixed;left:calc(45% + 22px);top:calc(45% + 5px);width:26px;height:30px;z-index:1000';document.body.append(logo);}
                  let replaces=0;
                  const observe=el=>{el.onclick=()=>window.open('/ad-landing');
                    new MutationObserver(()=>{if(!location.search || replaces>=2 || el.style.pointerEvents!=='none')return;
                      replaces++;const next=el.cloneNode();next.id='random-layer-'+replaces;next.style.pointerEvents='auto';
                      document.body.append(next);observe(next);
                    }).observe(el,{attributes:true,attributeFilter:['style']});};
                  observe(document.getElementById('dontfoid'));
                  p.onclick=e=>{if(!e.isTrusted)return;window.open('/ad-landing');
                    const v=document.createElement('video');host.append(v);v.muted=true;v.src='/stream';v.play()};'''
                mime = 'application/javascript'
            elif path == '/nested':
                body=b'<title>Episode</title><iframe src="/embed"></iframe>'
                mime='text/html'
            elif path == '/embed':
                body = b'<title>Lecture</title><script src="/frame.js"></script>'
                mime = 'text/html'
            elif path == '/frame.js':
                body = b"addEventListener('load',()=>{const f=document.createElement('iframe');f.src='/lazy';document.body.append(f)})"
                mime = 'application/javascript'
            elif path.lstrip('/') in scripts:
                mode = path.lstrip('/')
                lock = '<input type=password>' if mode == 'locked' else ''
                if mode == 'challenge':
                    lock = '<p>Verify you are human</p>'
                overlay = '<div class="ad-overlay" style="position:fixed;inset:0;z-index:999;background:transparent" onclick="location.href=&quot;/ad-landing&quot;"></div>' if mode == 'overlay' else ''
                banner = '<iframe title="Advertisement" src="/ad-403"></iframe>' if mode == 'adframe' else ''
                body = (f'<title>{mode} clip</title>{lock}{overlay}{banner}<button id=p>Play video</button>'
                        f'<div id=host></div><script src="/code/{mode}"></script>').encode()
                mime = 'text/html'
            elif path.startswith('/code/'):
                body = ("p.onclick=async e=>{if(!e.isTrusted)return; const v=document.createElement('video');"
                        "host.append(v);v.muted=true;" + scripts[path.split('/')[-1]] + '}').encode()
                mime = 'application/javascript'
            elif path in ('/stream', '/bytes', '/session-stream', '/advert-stream', '/recovered-stream'):
                body = advert.read_bytes() if path == '/advert-stream' else clip
                mime = 'application/octet-stream' if path == '/bytes' else 'video/webm'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *args):
            pass
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(str(cert), str(key))
    class Server(ThreadingHTTPServer):
        def get_request(self):
            conn, address = super().get_request()
            conn.settimeout(2)
            try:
                return tls.wrap_socket(conn, server_side=True), address
            except OSError:
                conn.close()
                raise
    server = Server(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    # Only the public fixture hostname is routed locally in test subprocesses.
    (root / 'sitecustomize.py').write_text("""
import os,socket
import certifi
certifi.where = lambda: os.environ['MEDIAHUB_FIXTURE_CA']
from mediahub import browser_network, public_download
port = int(os.environ['MEDIAHUB_FIXTURE_PORT'])
orig = socket.getaddrinfo
def lookup(host, remote_port, *args, **kwargs):
    if host in ('media.example.org','www.blogger.com'):
        return orig('127.0.0.1', port, *args, **kwargs)
    return orig(host, remote_port, *args, **kwargs)
socket.getaddrinfo = lookup
guard = public_download.check_connect
public_download.check_connect = lambda addr: None if addr[:2] == ('127.0.0.1', port) else guard(addr)
dial = browser_network.dial_public
browser_network.dial_public = lambda host, p: socket.create_connection(('127.0.0.1',port)) if host in ('media.example.org','www.blogger.com') else dial(host,p)
if os.environ.get('MEDIAHUB_FIXTURE_DROP_MEDIA_LOGS'):
    import json, requests
    original_request = requests.Session.request
    def filtered_request(self, method, url, *args, **kwargs):
        result = original_request(self, method, url, *args, **kwargs)
        if url.startswith('http://127.0.0.1:') and url.endswith('/se/log'):
            payload = result.json()
            payload['value'] = [item for item in payload['value'] if not json.loads(item['message'])['message']['method'].startswith('Network.')]
            result._content = json.dumps(payload).encode()
        return result
    requests.Session.request = filtered_request
""")
    try:
        yield {**os.environ, 'PATH': str(root) + os.pathsep + os.environ['PATH'],
               'MEDIAHUB_FIXTURE_CA': str(cert), 'PYTHONPATH': os.pathsep.join([str(root), str(ROOT)]),
               'MEDIAHUB_FIXTURE_PORT': str(server.server_port)}, hits
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize('mode', ['lazy', 'blob', 'embed', 'record', 'manifest', 'locked', 'drm', 'gated',
                                  'popups','redirect','repeated','overlay','adframe','cookie','pre_roll','skip_ad','nested','initial-redirect','shadow','servers','challenge','named-servers',
                                  'overlay-frame','overlay-reinserted','overlay-dialog','overlay-logo','challenge-frame',
                                  'blogger-frame','blogger-browser','theme-servers','select-servers',
                                  'ancestor-frame','ancestor-nested','ancestor-dialog','ancestor-partial-dialog','frame-manifest-parent','long-stream',
                                  'session-normal','session-quality','session-cross','session-denied','session-cors','session-private','dash-manifest'])
def test_browser_fallback_end_to_end(mode, player_site, tmp_path):
    env, hits = player_site
    hits.clear()
    if mode == 'frame-manifest-parent':
        env = {**env, 'MEDIAHUB_FIXTURE_DROP_MEDIA_LOGS': '1'}
    quality = '720' if mode == 'session-quality' else '360'
    result = subprocess.run([sys.executable, '-c', 'from mediahub.public_download import cli; cli()', 'video', quality,
                             str(tmp_path), f'https://media.example.org/{mode}', 'browser' if mode == 'blogger-browser' else 'extract'],
                            env=env, capture_output=True, text=True, timeout=80)
    if mode == 'gated':
        assert result.returncode and 'BROWSING:' not in result.stdout
        return
    assert 'BROWSING:' in result.stdout, (result.stderr,hits)
    if mode in ('session-denied', 'session-cors', 'session-private'):
        assert result.returncode and 'Browser media transfer failed' in result.stderr, result.stderr
        assert not any(path.endswith('.ts') for path in hits)
        assert '/private-playlist.m3u8' not in hits and not list(tmp_path.glob('*.mp4'))
        if mode == 'session-denied':
            assert '403' in result.stderr
        if mode == 'session-cors':
            assert 'CORS' in result.stderr
            assert 'browser could not read' in friendly_error(result.stderr)
        return
    if mode == 'long-stream':
        assert result.returncode and 'browser-only stream loaded' in result.stderr
        assert '5-minute clips / 32 MB' in friendly_error(result.stderr)
        assert 'RECORDING:' not in result.stderr and not list(tmp_path.glob('*.mp4'))
        return
    if mode in ('overlay-dialog', 'ancestor-dialog', 'ancestor-partial-dialog'):
        assert result.returncode and 'Browser could not activate Play' in result.stderr
        assert 'blocking Play' in friendly_error(result.stderr)
        assert '/stream' not in hits and '/ad-landing' not in hits
        assert not list(tmp_path.glob('*.mp4'))
        return
    if mode in ('locked', 'drm', 'challenge', 'challenge-frame'):
        reason = {'locked': 'subscription', 'drm': 'DRM', 'challenge': 'CAPTCHA', 'challenge-frame': 'CAPTCHA'}[mode]
        assert result.returncode and reason in result.stderr
        assert '/stream' not in hits
        assert not list(tmp_path.glob('*.mp4'))
        return
    assert result.returncode == 0, (result.stderr, hits)
    saved = next(tmp_path.glob('*.mp4'))
    probe = subprocess.check_output(['ffprobe', '-v', 'error', '-of', 'json', '-show_streams', str(saved)])
    codecs = {stream['codec_name'] for stream in json.loads(probe)['streams']}
    assert codecs == {'h264', 'aac'}
    if mode == 'record':
        assert 'RECORDING:' in result.stderr
        pcm = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(saved), '-vn', '-ac', '1',
                                       '-ar', '8000', '-f', 's16le', '-'])
        samples = array.array('h', pcm)
        assert len(samples) >= 7000 and max(samples) > 500
    expected = {'blob': '/bytes', 'record': '/bytes', 'manifest': '/stream0.ts', 'cookie':'/session-stream', 'frame-manifest-parent':'/stream0.ts', 'dash-manifest':'/dash/manifest.mpd'}
    if mode == 'dash-manifest':
        assert any(path.endswith('.m4s') for path in hits)
        assert 'Browser media transfer completed' in result.stderr
    if mode.startswith('session-'):
        case = mode.removeprefix('session-')
        expected[mode] = f'/session-media/{case}/{quality}.ts'
        assert f'/session-media/{case}/{quality}.m3u8' in hits
        other = '360' if quality == '720' else '720'
        assert f'/session-media/{case}/{other}.ts' not in hits
        assert 'Browser media transfer completed' in result.stderr
        assert 'HTTP Error 403' not in result.stderr and 'HTTP 403' not in result.stderr
    assert expected.get(mode, '/stream') in hits
    if mode in ('popups','redirect','repeated','overlay','overlay-frame','overlay-reinserted','overlay-logo'):
        assert '/ad-landing' not in hits
    if mode in ('overlay-frame', 'overlay-reinserted'):
        assert 'empty transparent layers=1' in result.stderr
        assert 'Cannot redefine property' not in result.stderr
        if mode == 'overlay-reinserted':
            assert result.stderr.count('empty transparent layers=1') == 3
    if mode == 'overlay-logo':
        assert 'clicking an exposed part' in result.stderr
    if mode == 'named-servers':
        assert '/wrong-language' not in hits
    if mode in ('ancestor-frame', 'ancestor-nested'):
        assert '/ad-landing' not in hits
        assert 'overlay(s) above the player iframe; ancestor depth=0' in result.stderr
        if mode == 'ancestor-nested':
            assert 'ancestor depth=1' in result.stderr
    if mode == 'frame-manifest-parent':
        assert 'source kind=blob' in result.stderr and 'duration=600' in result.stderr
        assert 'Manifest found in the player frame resource history' in result.stderr
        assert 'RECORDING:' not in result.stderr
    if mode in ('blogger-frame','blogger-browser','theme-servers','select-servers'):
        assert 'player kind=blogger-poster' in result.stderr
    if mode == 'blogger-frame':
        assert 'Blogger extractor could not read the current player layout' in result.stderr
    if mode in ('theme-servers','select-servers'):
        assert '/still-empty' in hits and '/wrong-language' not in hits and '/revisited-server' not in hits
        assert 'Trying alternative server 2/3' in result.stderr
        assert 'Trying alternative server 3/3' not in result.stderr
    if mode in ('pre_roll', 'skip_ad'):
        assert '/advert-stream' in hits and '/stream' in hits
        assert next(s for s in json.loads(probe)['streams'] if s['codec_type'] == 'video')['width'] == 128
    assert not list(tmp_path.glob('tmp*'))


def test_blogger_access_rejection_is_not_a_layout_retry(player_site, tmp_path):
    env, hits = player_site
    hits.clear()
    result = subprocess.run([sys.executable,'-c','from mediahub.public_download import cli; cli()','video','360',str(tmp_path),
                             'https://media.example.org/blogger-denied'],env=env,capture_output=True,text=True,timeout=30)
    assert result.returncode and 'HTTP Error 403' in result.stderr
    assert 'BROWSING:' not in result.stdout and '/stream' not in hits


def test_series_discovery_reads_only_episode_links_in_order(player_site, tmp_path):
    env, hits = player_site
    hits.clear()
    result = subprocess.run([sys.executable,'-m','mediahub.series_discover',
        'https://media.example.org/series-catalog',str(tmp_path)],env=env,capture_output=True,text=True,timeout=75)
    assert result.returncode == 0, result.stderr
    entries = json.loads(result.stdout)['entries']
    assert [entry['number'] for entry in entries] == [1,2,2.5,10]
    assert '/ad-landing' not in hits and not any(path.startswith('/ep-') for path in hits)


def test_chia_can_read_search_during_slow_document_load(player_site, tmp_path):
    env, hits = player_site
    hits.clear()
    result = subprocess.run([sys.executable, '-m', 'mediahub.anime_probe',
                             'https://media.example.org/delayed-browse?keyword=Fullmetal%20alchemist',
                             'chia', 'Fullmetal alchemist', str(tmp_path)],
                            env=env, capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stderr
    item, = json.loads(result.stdout)['results']
    assert item['title'] == 'Fullmetal Alchemist'
    assert item['counts'] == {'sub':51, 'dub':51}
    assert item['episodes_url'].endswith('/watch/fullmetal-alchemist')
    assert hits.count('/delayed-browse') == 1
    assert not any(path.startswith(('/watch/','/detail/')) for path in hits)


def test_chia_source_browser_imports_cards_without_resubmitting_or_playing(player_site, tmp_path):
    env, hits = player_site
    hits.clear()
    result = subprocess.run([sys.executable, '-m', 'mediahub.anime_probe',
                             'https://media.example.org/browse?keyword=Demo', 'chia', 'Demo', str(tmp_path)],
                            env=env, capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stderr
    item, = json.loads(result.stdout)['results']
    assert item['counts'] == {'sub':12, 'dub':8}
    assert item['url'].endswith('/detail/demo') and item['episodes_url'].endswith('/watch/demo')
    assert not any(path.startswith(('/wrong','/watch/','/detail/')) for path in hits)


@pytest.mark.parametrize('profile,path', [('wordpress','anime-search'),('allmanga','anime-search'),('generic','anime-form'),('allmanga','anime-partial'),('generic','anime-not-found')])
def test_anime_search_browser_process_and_language_catalogs(profile,path,player_site,tmp_path):
    env,hits=player_site;hits.clear()
    result=subprocess.run([sys.executable,'-m','mediahub.anime_probe',f'https://media.example.org/{path}?query=Demo',
                           profile,'Demo',str(tmp_path)],env=env,capture_output=True,text=True,timeout=35)
    if path=='anime-not-found':
        assert result.returncode and 'HTTP 404' in json.loads(result.stdout)['error']
        return
    assert result.returncode==0,result.stderr
    data=json.loads(result.stdout)
    assert [r['languages'] for r in data['results']]==([['sub'],['dub']] if profile=='allmanga' and path!='anime-partial' else [['sub']])
    if path=='anime-partial':assert '403' in data['notice']
    assert not any(path.startswith('/series/') for path in hits)
    if profile=='generic':assert 'Submitted the visible site search field' in result.stderr


@pytest.mark.parametrize('page', ['transfer-403', 'transfer-403-refused', 'transfer-401', 'transfer-402'])
def test_media_http_rejection_fallback(page, player_site, tmp_path):
    env, hits = player_site
    hits.clear()
    # Exercise the CLI's error handling with the same fixture-only socket guard.
    result = subprocess.run([sys.executable, '-c', 'from mediahub.public_download import cli; cli()', 'video', '360',
                             str(tmp_path), f'https://media.example.org/{page}'],
                            env=env, capture_output=True, text=True, timeout=80)
    assert 'Traceback' not in result.stderr, result.stderr
    assert f'/rejected-media-{page.split("-")[1]}' in hits
    if page.startswith('transfer-403'):
        assert result.stdout.count('BROWSING:') == 1, result.stderr
        assert 'Trying the original page once' in result.stderr
        assert '/recover-media.js' in hits
    else:
        assert 'BROWSING:' not in result.stdout
        assert '/recover-media.js' not in hits
    if page == 'transfer-403':
        assert result.returncode == 0, (result.stderr, hits)
        assert hits.count('/recovered-stream') >= 2  # browser playback + native transfer
        saved = next(tmp_path.glob('*.mp4'))
        streams = json.loads(subprocess.check_output([
            'ffprobe', '-v', 'error', '-of', 'json', '-show_streams', str(saved)]))['streams']
        assert {s['codec_name'] for s in streams} == {'h264', 'aac'}
        assert next(s for s in streams if s['codec_type'] == 'video')['width'] == 128
    else:
        assert result.returncode != 0
        assert 'Media request rejected (HTTP ' in result.stderr
        assert not list(tmp_path.glob('*.mp4'))
        message = friendly_error(result.stderr)
        expected = 'media server refused' if page.endswith('refused') else 'permission'
        assert expected in message, (message, result.stderr)
    assert not list(tmp_path.glob('tmp*'))


@pytest.mark.parametrize('mode', ['mixed-manifests','recover-manifest-server','recover-manifest-server-async','invalid-manifest','late-player-server'])
def test_invalid_manifest_recovery_and_late_player_end_to_end(mode, player_site, tmp_path):
    env, hits = player_site
    hits.clear()
    result = subprocess.run([sys.executable,'-c','from mediahub.public_download import cli; cli()',
        'video','360',str(tmp_path),f'https://media.example.org/{mode}','browser'],
        env=env,capture_output=True,text=True,timeout=80)
    assert 'must-not-appear-in-log' not in result.stderr
    if mode == 'invalid-manifest':
        assert result.returncode and 'No valid media manifest' in result.stderr
        assert 'invalid video playlist' in friendly_error(result.stderr)
        assert 'update yt-dlp' not in friendly_error(result.stderr)
        assert not list(tmp_path.glob('*.mp4'))
        # Initial player request plus one bounded validation fetch, not endless retries.
        assert hits.count('/not-hls.m3u8') == 2
        return
    assert result.returncode == 0, result.stderr
    saved = next(tmp_path.glob('*.mp4'))
    data = json.loads(subprocess.check_output(['ffprobe','-v','error','-of','json','-show_streams',str(saved)]))
    assert {stream['codec_name'] for stream in data['streams']} == {'h264','aac'}
    if mode == 'late-player-server':
        assert '/frame-manifest' not in hits and '/stream' in hits
        assert 'Trying alternative server' not in result.stderr
    else:
        assert '/not-hls.m3u8' in hits and '/stream0.ts' in hits
        assert 'Skipping invalid manifest candidate 1/6' in result.stderr
        assert 'content=json' in result.stderr
        if mode.startswith('recover-manifest-server'):
            assert 'Trying alternative server 1/3' in result.stderr
        else:
            assert 'Trying alternative server' not in result.stderr
