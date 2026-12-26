import time
from xml.etree import ElementTree as ET

import pytest

from mediahub.app import create_app
from mediahub.public_download import save_media
from test_anime import anime_ui
from test_subtitles import VTT, SRT, video


@pytest.fixture
def setup(tmp_path):
    app = create_app(tmp_path)
    app.testing = True
    return app, app.test_client(), app.extensions['store']


def saved(store, job=None, kind='video', title='Episode <1> & 日本語'):
    job = job or store.add(f'https://example.org/watch/{time.time_ns()}', kind, '720' if kind == 'video' else '192')
    path = store.root / 'downloads' / job['id'] / ('episode.mp3' if kind == 'audio' else 'episode.mp4')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'0123456789abcdef')
    store.update(job['id'], status='complete', filename=str(path.relative_to(store.root)), title=title)
    return store.get(job['id']), path


@pytest.mark.parametrize('kind,mime', [('video','video/mp4'), ('audio','audio/mpeg')])
def test_vlc_can_seek_without_a_browser_session(setup, kind, mime):
    app, client, store = setup
    job, _ = saved(store, kind=kind)
    # New clients model VLC: no Media Hub cookies or CSRF headers.
    url = f'/api/jobs/{job["id"]}/file?play=1'
    head = client.head(url)
    assert head.status_code == 200 and head.mimetype == mime
    assert head.headers['Content-Length'] == '16'
    response = app.test_client().get(url, headers={'Range':'bytes=4-9'})
    assert response.status_code == 206 and response.data == b'456789'
    assert response.headers['Content-Range'] == 'bytes 4-9/16'
    assert response.headers['Accept-Ranges'] == 'bytes'
    assert response.headers['Content-Disposition'].startswith('inline;')
    assert client.get(url, headers={'Range':'bytes=100-200'}).status_code == 416
    assert client.get(url, headers={'Host':'attacker.example'}).status_code == 403


def captioned_job(store, video, *, french=SRT):
    job, path = saved(store)
    en, fr = video.with_suffix('.vtt'), video.with_suffix('.srt')
    en.write_bytes(VTT)
    fr.write_bytes(french)
    metadata = save_media([video], 'video', '720', path,
                          [{'path': en, 'language': 'en'}, {'path': fr, 'language': 'fr'}])
    store.update(job['id'], **metadata)
    return job['id'], path


def test_browser_preview_reads_only_saved_mp4_streams(setup, video):
    _, client, store = setup
    ident, path = captioned_job(store, video)
    before = path.read_bytes()
    url = f'/api/jobs/{ident}/subtitles/'
    first = client.get(url + '0.vtt')
    assert first.status_code == 200 and first.mimetype == 'text/vtt'
    assert first.data.startswith(b'WEBVTT') and b'Hello from subtitles' in first.data
    assert b'00:00.500 --> 00:01.750' in first.data
    assert b'Bonjour' in client.get(url + '1.vtt').data
    assert first.headers['Cache-Control'] == 'no-store'
    assert path.read_bytes() == before
    for invalid in ('-1.vtt', '2.vtt', '0:1.vtt'):
        assert client.get(url + invalid).status_code == 404
    store.update(ident, status='processing')
    assert client.get(url + '0.vtt').status_code == 404
    store.update(ident, status='complete', filename=str(video))
    assert client.get(url + '0.vtt').status_code == 404
    store.update(ident, filename=str(path.relative_to(store.root)))
    path.write_bytes(b'bad MP4')
    assert client.get(url + '0.vtt').status_code == 422
    path.unlink()
    assert client.get(url + '0.vtt').status_code == 404


def test_preview_loads_default_cues_and_can_change_language(anime_ui, video):
    driver, url, store = anime_ui
    captioned_job(store, video)
    driver.cdp('Emulation.setDeviceMetricsOverride', width=360, height=800, deviceScaleFactor=1, mobile=True)
    driver.call('/url', {'url': url + '#library'})
    def wait(expression):
        deadline = time.monotonic() + 8
        while not driver.script('return ' + expression):
            assert time.monotonic() < deadline, expression
            time.sleep(.05)
    wait(r'document.querySelector("[data-focus-key$=\":play\"]")')
    driver.script(r'document.querySelector("[data-focus-key$=\":play\"]").click()')
    wait('document.querySelector("#player-body video")?.textTracks[0]?.cues?.length')
    assert driver.script('''
      const tracks=document.querySelector('#player-body video').textTracks;
      return [tracks.length, tracks[0].mode, tracks[0].label, tracks[0].cues[0].text, tracks[1].label];
    ''') == [2, 'showing', 'English', 'Hello from subtitles', 'French']
    driver.script('''
      const tracks=document.querySelector('#player-body video').textTracks;
      tracks[0].mode='disabled'; tracks[1].mode='showing';
    ''')
    wait('document.querySelector("#player-body video").textTracks[1].cues?.[0]?.text==="Bonjour"')
    driver.script("document.querySelector('#close-player').click()")
    wait('!document.querySelector("#player-body video")')


def batch(store):
    entries = [dict(url=f'https://example.org/episode/{i}',label=f'Episode {i}',backups=[]) for i in range(1,6)]
    group = store.add_batch('Series <Sub> & 日本語\x01', entries, 'video','720','browser','a'*32)
    return group['id'], store.batch_jobs(group['id'])


def test_playlist_only_contains_existing_complete_files_in_queue_order(setup):
    _, client, store = setup
    ident, jobs = batch(store)
    saved(store, jobs[3])  # Completion order must not change episode order.
    saved(store, jobs[0])
    _, missing = saved(store, jobs[2]); missing.unlink()
    saved(store, jobs[4]); store.update(jobs[4]['id'], status='processing')
    with store.connect() as db:
        db.execute('UPDATE jobs SET episode_label=? WHERE id=?', ('Episode 1 <Sub> & 日本語\x00', jobs[0]['id']))
    response = client.get(f'/api/series/{ident}/playlist.xspf', base_url='http://127.0.0.1:8083')
    assert response.status_code == 200 and response.mimetype == 'application/xspf+xml'
    tree = ET.fromstring(response.data)
    ns = {'x':'http://xspf.org/ns/0/'}
    assert tree.find('x:title', ns).text == 'Series <Sub> & 日本語'
    tracks = tree.findall('x:trackList/x:track', ns)
    locations = [track.find('x:location',ns).text for track in tracks]
    assert locations == [f'http://127.0.0.1:8083/api/jobs/{jobs[i]["id"]}/file?play=1' for i in (0,3)]
    assert tracks[0].find('x:title',ns).text == 'Episode 1 <Sub> & 日本語'
    for location in locations:
        assert client.get(location, headers={'Range':'bytes=0-3'}).data == b'0123'
    assert b'example.org' not in response.data and bytes(str(store.root),'utf8') not in response.data
    assert response.headers['Cache-Control'] == 'no-store'
    download = client.get(f'/api/series/{ident}/playlist.xspf?download=1')
    assert download.headers['Content-Disposition'].startswith('attachment;')
    saved(store, jobs[1])
    assert len(ET.fromstring(client.get(f'/api/series/{ident}/playlist.xspf').data).findall('x:trackList/x:track', ns)) == 3


def test_empty_playlist_and_help_report_readiness_without_launching(setup):
    _, client, store = setup
    ident, jobs = batch(store)
    assert client.get(f'/api/series/{ident}/playlist.xspf').status_code == 409
    for kind, key in [('series',ident), ('jobs',jobs[0]['id'])]:
        page = client.get(f'/vlc/{kind}/{key}')
        assert page.status_code == 200 and b'No saved' in page.data and b'id="vlc-launch"' not in page.data
    assert client.get('/api/series/'+'b'*32+'/playlist.xspf').status_code == 404
    assert client.get('/vlc/jobs/'+'b'*32).status_code == 404
    assert client.get('/vlc/unknown/'+'b'*32).status_code == 404
    assert client.get('/vlc/jobs/not-an-id').status_code == 404


@pytest.mark.parametrize('status,expected', [
    ('included','Subtitles included: English, Japanese.'),
    ('none','No separate subtitles found.'),
    ('partial','Subtitles partly saved: English, Japanese.'),
    ('unavailable','Subtitles could not be saved.'),
    ('unknown','Subtitle availability was not checked for this saved file.'),
])
def test_vlc_subtitle_help_explains_saved_track_status(setup, status, expected):
    _, client, store = setup
    job,_=saved(store,title='Test video')
    store.update(job['id'],subtitle_status=status,subtitle_languages=['en','ja'],subtitle_count=2)
    page=client.get(f'/vlc/jobs/{job["id"]}').text
    assert expected in page
    assert 'VLC’s subtitle menu' in page
    assert 'does not guarantee a separate subtitle track was saved' in page
    if status in ('partial','unavailable'):
        assert 'Diagnostics in Library' in page
    if status=='unknown':
        assert 'Download it again' in page
    audio,_=saved(store,kind='audio')
    assert 'id="vlc-subtitles"' not in client.get(f'/vlc/jobs/{audio["id"]}').text


@pytest.mark.parametrize('escape', ['absolute','traversal','symlink'])
def test_vlc_does_not_expose_files_outside_download_directory(setup, escape):
    _, client, store = setup
    ident, jobs = batch(store)
    job, path = saved(store, jobs[0])
    secret = store.root / 'private.txt'; secret.write_text('private')
    if escape == 'symlink':
        path.unlink(); path.symlink_to(secret)
    else:
        filename = str(secret) if escape == 'absolute' else f'downloads/{job["id"]}/../../private.txt'
        store.update(job['id'], filename=filename)
    assert client.get(f'/api/jobs/{job["id"]}/file?play=1').status_code == 404
    assert client.get(f'/api/series/{ident}/playlist.xspf').status_code == 409
    assert b'No saved' in client.get(f'/vlc/jobs/{job["id"]}').data


def test_fallback_escapes_titles_and_keeps_links_local(setup):
    _, client, store = setup
    job, _ = saved(store, title='<script>alert(1)</script>')
    page = client.get(f'/vlc/jobs/{job["id"]}', base_url='http://127.0.0.1:8083')
    assert b'<script>alert(1)</script>' not in page.data
    assert b'&lt;script&gt;alert(1)&lt;/script&gt;' in page.data
    assert f'http://127.0.0.1:8083/api/jobs/{job["id"]}/file?play=1'.encode() in page.data
    assert b'Save file' in page.data and b'Keep Termux' in page.data


def test_mobile_vlc_links_preview_and_fallback(anime_ui):
    driver, url, store = anime_ui
    ident, jobs = batch(store)
    job, _ = saved(store, jobs[0])
    driver.cdp('Emulation.setDeviceMetricsOverride',width=360,height=800,deviceScaleFactor=1,mobile=True)
    driver.cdp('Emulation.setUserAgentOverride',userAgent='Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/130.0.0.0 Mobile Safari/537.36')
    driver.call('/url', {'url':url})
    def wait(expression):
        deadline=time.monotonic()+8
        while not driver.script('return '+expression):
            assert time.monotonic()<deadline, expression
            time.sleep(.05)
    wait('document.querySelector("#series-groups .series-card button")')
    assert driver.script('return document.querySelectorAll("#jobs article").length') == 0
    driver.script('document.querySelector("#series-groups .series-card button").click()')
    wait(r'document.querySelector("#jobs a[href^=\"intent:\"]")')
    links = driver.script(r'return [...document.querySelectorAll("a[href^=\"intent:\"]")].map(e=>e.getAttribute("href"))')
    assert len(links) == 3
    assert any(f'/playlist.xspf?start={job["id"]}#Intent;' in link for link in links)
    assert any('/playlist.xspf#Intent;' in link for link in links)
    assert any(f'/jobs/{job["id"]}/file?play=1#Intent;' in link for link in links)
    driver.script(r'document.querySelector("[data-focus-key$=\":play\"]").click()')
    assert driver.script('return document.querySelector("#player-dialog").open')
    assert driver.script('return document.querySelector("#player-body>a").getAttribute("href")').startswith('intent://')
    driver.call('/url', {'url':f'{url}/vlc/series/{ident}'})
    wait('document.querySelector("#vlc-launch")?.getAttribute("href")?.startsWith("intent:")')
    assert driver.script('return !document.querySelector("#vlc-launch").hidden')
    assert driver.script('return document.querySelector("#vlc-url").value') == f'{url}/api/series/{ident}/playlist.xspf'
    assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    driver.cdp('Emulation.setUserAgentOverride',userAgent='Mozilla/5.0 (X11; Linux x86_64) Chrome/130.0.0.0')
    driver.call('/url', {'url':f'{url}/vlc/jobs/{job["id"]}'})
    wait('document.querySelector("#vlc-launch")?.getAttribute("href")?.startsWith("intent:")')
    assert driver.script('return document.querySelector("#vlc-launch").hidden')
