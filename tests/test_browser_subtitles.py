"""Subtitles use only the selected player and its live anonymous transport."""
import json
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from mediahub import browser_probe, browser_transfer
from test_browser_playback import player_site
from test_browser_transfer import Driver
from test_player_controls import controls_driver

VTT = b'WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nA subtitle.\n'
ASS = b'[Script Info]\nScriptType: v4.00+\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,A subtitle.\n'


def subtitle_page(driver, markup, setup=''):
    driver.script('''
      document.body.innerHTML=arguments[0];delete window.jwplayer;delete window.videojs;
      delete window.__mediaHubSubtitleScope;delete performance.getEntriesByType;
      window.__mediaHubEncrypted=false;
    ''', markup)
    if setup:
        driver.script(setup)
    return driver.script(browser_probe.INSPECT)


def test_native_tracks_are_scoped_to_selected_visible_video(controls_driver):
    state = subtitle_page(controls_driver, '''
      <video style="width:500px;height:300px"><track kind="subtitles" srclang="en" label="English" default src="https://media.example.org/en.vtt">
      <track kind="chapters" src="https://media.example.org/chapters.vtt"><track kind="captions" src="file:///tmp/private.vtt"></video>
      <video style="width:30px;height:30px"><track kind="subtitles" src="https://media.example.org/wrong-episode.vtt"></video>
      <div class="ad-container"><video style="width:900px;height:800px"><track src="https://media.example.org/ad.vtt"></video></div>''')
    assert len(state['subtitles']) == 1
    track = state['subtitles'][0]
    assert track['url'].endswith('/en.vtt') and track['language'] == 'en' and track['default']
    assert track['label'] == 'English'


def test_current_jwplayer_playlist_item_only(controls_driver):
    state = subtitle_page(controls_driver, '<div class="jwplayer" id="chosen"><video width="500" height="300"></video></div>', '''
      window.jwplayer=()=>({getContainer:()=>document.getElementById('chosen'),getPlaylistIndex:()=>1,
        getPlaylist:()=>[{tracks:[{file:'https://media.example.org/old.vtt',kind:'captions'}]},
          {tracks:[{file:'https://media.example.org/current.ass',kind:'captions',label:'English ASS',language:'en'},
                   {file:'https://media.example.org/thumbs.vtt',kind:'thumbnails'}]}]});
    ''')
    assert [t['url'] for t in state['subtitles']] == ['https://media.example.org/current.ass']
    assert state['subtitles'][0]['label'] == 'English ASS'
    controls_driver.script('window.jwplayer=()=>({getContainer:()=>document.createElement("div"),getPlaylist:()=>[{tracks:[{file:"https://media.example.org/wrong.vtt"}]}]})')
    assert controls_driver.script(browser_probe.INSPECT)['subtitles'] == []


def test_videojs_remote_tracks_and_exposed_texttrack_urls(controls_driver):
    state = subtitle_page(controls_driver, '<div class="video-js" id="chosen"><video width="500" height="300"></video></div>', '''
      const video=document.querySelector('video');
      const native=video.addTextTrack('subtitles','French','fr');native.src='https://media.example.org/fr.srt';
      window.videojs={getPlayer:id=>({el:()=>document.getElementById(id),remoteTextTrackEls:()=>[
        {src:'https://media.example.org/en.vtt',track:{kind:'subtitles',language:'en',label:'English'}},
        {src:'https://media.example.org/chapters.vtt',track:{kind:'chapters'}}]})};
    ''')
    assert {t['url'] for t in state['subtitles']} == {'https://media.example.org/fr.srt','https://media.example.org/en.vtt'}
    assert {t['language'] for t in state['subtitles']} == {'en','fr'}


def test_ass_resource_history_survives_initial_source_but_not_episode_change(controls_driver):
    state = subtitle_page(controls_driver, '<video width="500" height="300"></video>', '''
      const video=document.querySelector('video');
      Object.defineProperty(video,'readyState',{value:4});
      Object.defineProperty(video,'currentSrc',{value:'blob:current',configurable:true});
      window.__mediaHubSubtitleScope={video,src:'',since:performance.now()-10000};
      performance.getEntriesByType=kind=>kind==='resource' ? [
        {name:'https://media.example.org/current.ass',startTime:performance.now()-1000,initiatorType:'fetch',responseStatus:200},
        {name:'https://media.example.org/old.vtt',startTime:performance.now()-31000,initiatorType:'fetch',responseStatus:200}
      ] : [];
    ''')
    assert [t['url'] for t in state['subtitles']] == ['https://media.example.org/current.ass']
    controls_driver.script("Object.defineProperty(document.querySelector('video'),'currentSrc',{value:'blob:next',configurable:true})")
    assert controls_driver.script(browser_probe.INSPECT)['subtitles'] == []


def test_resource_history_is_not_used_for_ambiguous_players_or_ads(controls_driver):
    markup = '<video width="500" height="300"></video><video width="50" height="30"></video>'
    state = subtitle_page(controls_driver, markup, '''
      Object.defineProperty(document.querySelector('video'),'readyState',{value:4});
      performance.getEntriesByType=()=>[{name:'https://media.example.org/ambiguous.ass',startTime:performance.now(),initiatorType:'fetch'}];
    ''')
    assert state['subtitles'] == []
    controls_driver.script("document.body.className='vjs-ad-playing';document.querySelector('video').innerHTML='<track src=\"https://media.example.org/ad.vtt\">'")
    assert controls_driver.script(browser_probe.INSPECT)['subtitles'] == []
    controls_driver.script("document.body.className=''")


def test_frame_candidates_reject_private_failed_and_previous_server_history(monkeypatch):
    monkeypatch.setattr(browser_probe.time, 'monotonic', lambda: 100)
    state = {'video':True, 'subtitles':[
        {'url':'https://media.example.org/current.ass','source':'resource','age':1,'status':200},
        {'url':'https://media.example.org/previous.ass','source':'resource','age':10,'status':200},
        {'url':'https://media.example.org/failed.vtt','source':'resource','age':1,'status':403},
        {'url':'http://127.0.0.1/private.vtt','source':'track'},
        {'url':'https://user:secret@media.example.org/credentials.vtt','source':'track'},
        {'url':'https://media.example.org/en.vtt','source':'track','default':True,'ext':'vtt'},
    ]}
    candidates = browser_probe.frame_subtitle_candidates(state, 95)
    assert [t['url'] for t in candidates] == ['https://media.example.org/current.ass','https://media.example.org/en.vtt']
    assert candidates[1]['default'] and candidates[1]['ext'] == 'vtt'
    for flag in ('advertising','locked','encrypted','challenge'):
        assert browser_probe.frame_subtitle_candidates({**state,flag:True},95) == []


def test_browser_sidecars_use_transport_and_preserve_shared_budget(tmp_path):
    driver = Driver([VTT,b'',ASS,b''])
    transport = browser_transfer.BrowserTransport(driver)
    deadline = transport.deadline
    report = {}
    tracks = browser_transfer.download_player_subtitles(driver, [
        {'url':'https://media.example.org/en.vtt','language':'en','label':'English'},
        {'url':'https://media.example.org/ja.ass','language':'ja','label':'Japanese'}], tmp_path, transport, report)
    assert [Path(t['path']).read_bytes() for t in tracks] == [VTT,ASS]
    assert report['seen'] == 2 and not report.get('failed')
    assert transport.received == len(VTT)+len(ASS) and transport.deadline == deadline
    assert transport.requests == 2 and not transport.closing and not transport.active
    transport.close()


def test_failed_browser_subtitle_keeps_video_usable_and_redacts_log(tmp_path,capsys):
    driver = Driver([b'Forbidden'],status=403)
    report = {}
    assert browser_transfer.download_player_subtitles(driver,[{'url':'https://media.example.org/hidden.vtt?secret=token'}],tmp_path,subtitle_report=report) == []
    assert report['failed'] == 1 and list(tmp_path.iterdir()) == []
    log = capsys.readouterr().err
    assert 'secret' not in log and 'hidden.vtt' not in log and 'video will still be saved' in log


def test_caption_storage_failure_is_optional(tmp_path, monkeypatch):
    def fail(**kwargs):
        raise OSError('disk unavailable')
    monkeypatch.setattr(browser_transfer.tempfile, 'mkdtemp', fail)
    report = {}
    assert browser_transfer.download_player_subtitles(Driver([]), [
        {'url':'https://media.example.org/en.vtt'}], tmp_path, subtitle_report=report) == []
    assert report == {'seen':1,'failed':1}


@pytest.fixture(scope='module')
def subtitle_site(player_site):
    env,_ = player_site
    root = Path(env['MEDIAHUB_FIXTURE_CA']).parent
    hits = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path=urlsplit(self.path).path
            hits.append((path,self.headers.get('Sec-Fetch-Mode'),self.headers.get('Cookie','')))
            if path in ('/direct','/manifest','/broken'):
                body=(f'<title>Caption test</title><iframe width="600" height="400" src="/player{path}"></iframe>'
                      '<iframe title="Advertisement" src="/ad"></iframe>').encode()
                mime='text/html'
            elif path == '/ad':
                body=b'<video width="900" height="900"><track src="/wrong.vtt"></video>';mime='text/html'
            elif path.startswith('/player/'):
                subtitle='/denied.vtt' if path.endswith('/broken') else '/en.vtt'
                source="v.src='/stream';v.play();"
                if path.endswith('/manifest'):
                    source="""const m=new MediaSource();v.src=URL.createObjectURL(m);
                      await new Promise(r=>m.addEventListener('sourceopen',r,{once:true}));
                      const b=m.addSourceBuffer('video/webm; codecs="vp8,vorbis"');
                      b.appendBuffer(await (await fetch('/stream')).arrayBuffer());
                      await new Promise(r=>b.addEventListener('updateend',r,{once:true}));
                      m.duration=600;v.play();await (await fetch('/master.m3u8')).text();"""
                body=(f'<video id=v width="500" height="300" muted controls loop><track kind="subtitles" srclang="en" label="English" src="{subtitle}"></video>'
                      f'<script>document.cookie="visitor=captions;path=/;secure";(async()=>{{{source}}})()</script>').encode()
                mime='text/html'
            elif path == '/en.vtt':
                if self.headers.get('Sec-Fetch-Mode') != 'cors' or 'visitor=captions' not in self.headers.get('Cookie',''):
                    self.send_error(403);return
                body=VTT;mime='text/vtt'
            elif path == '/denied.vtt':
                self.send_error(403);return
            elif path == '/master.m3u8':
                body=(root/'stream.m3u8').read_bytes();mime='application/vnd.apple.mpegurl'
            elif path == '/stream0.ts':
                body=(root/'stream0.ts').read_bytes();mime='video/mp2t'
            elif path == '/stream':
                body=(root/'v.webm').read_bytes();mime='video/webm'
            else:
                self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(body)));self.end_headers()
            self.wfile.write(body)
        def log_message(self,*args): pass
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain(str(root/'test.pem'),str(root/'test.key'))
    class Server(ThreadingHTTPServer):
        def get_request(self):
            conn,address=super().get_request();conn.settimeout(2)
            try:return tls.wrap_socket(conn,server_side=True),address
            except OSError:conn.close();raise
    server=Server(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield {**env,'MEDIAHUB_FIXTURE_PORT':str(server.server_port)},hits
    finally:server.shutdown();server.server_close();thread.join()


@pytest.mark.parametrize('mode',['direct','manifest','broken'])
def test_live_selected_frame_subtitle_handoff(mode,subtitle_site,tmp_path):
    env,hits=subtitle_site;hits.clear()
    result=subprocess.run([sys.executable,'-m','mediahub.browser_probe',f'https://media.example.org/{mode}',str(tmp_path),'video','720'],
                          env=env,capture_output=True,text=True,timeout=90)
    assert result.returncode == 0,result.stderr
    data=json.loads(result.stdout)
    if mode=='broken':
        assert data['subtitles'] == [] and data['subtitle_report']['failed'] == 1
    else:
        assert len(data['subtitles']) == 1
        track=data['subtitles'][0]
        assert not Path(track['path']).is_absolute() and (tmp_path/track['path']).read_bytes() == VTT
        assert track['language']=='en' and track['label']=='English'
        assert any(path=='/en.vtt' and fetch_mode=='cors' and 'visitor=captions' in cookie for path,fetch_mode,cookie in hits)
    assert '/wrong.vtt' not in [path for path,_,_ in hits]
    assert 'subtitle_candidates' not in data
    assert data['source']=='files' if mode=='manifest' else data['source'].endswith('/stream')
