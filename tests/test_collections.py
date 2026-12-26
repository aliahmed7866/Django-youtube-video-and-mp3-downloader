import json
import shutil
import subprocess
import time
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from mediahub.app import create_app
from mediahub.cast import clean_abandoned, has_start_buffer
from mediahub.store import Store
from test_series import client, create
from test_vlc import captioned_job, saved
from test_subtitles import video
from test_anime import anime_ui


def test_collections_survive_restart_and_do_not_crowd_out_individual_downloads(client):
    http, headers, store = client
    one, _ = saved(store)
    group, _ = create(client)
    jobs = store.batch_jobs(group)
    saved(store, jobs[0])
    saved(store, jobs[2])
    url = f'/api/series/{group}/watched'
    assert http.post(url, json={'id': jobs[0]['id'], 'watched': True}).status_code == 403
    for job in [one, jobs[1]]:
        assert http.post(url, headers=headers, json={'id': job['id'], 'watched': True}).status_code in (404, 409)
    assert http.post(url, headers=headers, json={'id': jobs[2]['id'], 'watched': True, 'through': True}).json['updated'] == 2
    assert [job['watched'] for job in Store(store.root).batch_jobs(group)] == [1, 0, 1]
    summary = http.get('/api/jobs?limit=1&singles=1').json
    assert [j['id'] for j in summary['jobs']] == [one['id']]
    assert summary['series'][0]['watched'] == 2 and summary['total'] == 4
    assert http.post(url, headers=headers, json={'id': jobs[0]['id'], 'watched': False}).status_code == 200
    assert store.batches()[0]['watched'] == 1


def test_no_active_or_unconfirmed_bulk_deletion_and_no_empty_collection(client):
    http, headers, store = client
    group, _ = create(client)
    jobs = store.batch_jobs(group)
    other, other_path = saved(store)
    keys = [job['id'] for job in jobs]
    _, first_path = saved(store, jobs[0])
    _, second_path = saved(store, jobs[1])
    url = f'/api/series/{group}'
    all_files = {'scope':'all', 'ids':keys}
    assert http.delete(url, json=all_files).status_code == 403
    assert http.delete(url, headers=headers, json={}).status_code == 400
    assert http.delete(url, headers=headers, json=all_files).status_code == 409
    assert http.post(url+'/watched', headers=headers, json={'id':keys[0], 'watched':True}).status_code == 200
    assert http.delete(url, headers=headers, json={'scope':'watched', 'ids':keys[:2]}).status_code == 409
    assert first_path.exists() and second_path.exists()
    assert http.delete(url, headers=headers, json={'scope':'watched', 'ids':keys[:1]}).json == {'removed':1}
    assert not first_path.parent.exists() and second_path.exists()
    assert http.delete(url, headers=headers, json=all_files).status_code == 409
    http.post(url+'/cancel', headers=headers)
    assert http.delete(url, headers=headers, json={'scope':'all','ids':[keys[1],other['id']]}).status_code == 409
    assert http.delete(url, headers=headers, json={'scope':'all','ids':keys[1:]}).json == {'removed':2}
    assert not second_path.parent.exists() and store.batches() == []
    assert other_path.is_file() and store.get(other['id'])
    assert http.delete(url, headers=headers, json=all_files).status_code == 404


def test_remove_last_single_item_and_retry_failed_cleanup(client, monkeypatch):
    http, headers, store = client
    group, _ = create(client, count=1)
    job, path = saved(store, store.batch_jobs(group)[0])
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise PermissionError()
        patch.setattr('mediahub.collections.shutil.rmtree', fail)
        result = http.delete('/api/jobs/' + job['id'], headers=headers)
        assert result.status_code == 500 and path.exists() and store.batches() == []
    create_app(store.root)
    assert not path.exists()
    with store.connect() as db:
        assert not db.execute('SELECT * FROM pending_removals').fetchall()
        assert not db.execute('SELECT * FROM batches').fetchall()


def test_start_playlist_stops_at_gap_and_validates_membership(client):
    http, _, store = client
    group, _ = create(client, count=5)
    jobs = store.batch_jobs(group)
    for index in (0, 1, 2, 4):
        saved(store, jobs[index])
    base = f'/api/series/{group}/playlist.xspf?start='
    start = jobs[1]['id']
    playlist = ET.fromstring(http.get(base + start).data)
    assert [t.text for t in playlist.findall('.//{*}track/{*}title')] == ['Episode 2','Episode 3']
    page = http.get(f'/vlc/series/{group}?start={start}').text
    assert f'playlist.xspf?start={start}' in page and '2 consecutive' in page
    assert http.get(base + jobs[3]['id']).status_code == 409
    assert http.get(base + saved(store)[0]['id']).status_code == 404


def test_continuous_range_validation(client, monkeypatch):
    http, headers, store = client
    group, _ = create(client)
    jobs = store.batch_jobs(group)
    ids = [job['id'] for job in jobs]
    for job in jobs[:2]:
        saved(store, job)
    url = f'/api/series/{group}/continuous'
    assert http.post(url, json={'ids':ids[:2]}).status_code == 403
    for selection in [[],ids[:1],ids[:2][::-1],ids[::2],ids,ids[:1]*2,[ids[0],saved(store)[0]['id']]]:
        assert http.post(url, headers=headers,json={'ids':selection}).status_code == 409
    monkeypatch.setattr('mediahub.cast.shutil.disk_usage', lambda _:SimpleNamespace(free=100))
    assert http.post(url, headers=headers,json={'ids':ids[:2]}).status_code == 409
    assert not list(store.root.glob('.mediahub-cast-*'))


def sample(store, job, color, size='96x64', seconds=1):
    _, path = saved(store, job)
    caption = path.with_suffix('.srt')
    caption.write_text(f"1\n00:00:00,050 --> 00:00:00,600\n{color}\n")
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c={color}:s={size}:r=24:d={seconds}',
                    '-f', 'lavfi', '-i', f'anullsrc=r=48000:cl=stereo:d={seconds}', '-i', str(caption),
                    '-c:v', 'libx264', '-c:a', 'aac', '-c:s', 'mov_text', '-metadata:s:s:0', 'language=eng',
                    str(path)], check=True)
    return path


def wait_copy(http):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        state = http.get('/api/jobs').json['cast']
        if state['state'] != 'preparing':
            return state
        time.sleep(.05)
    pytest.fail('Continuous MP4 preparation timed out')


def brightest(path, at):
    # Decode video only, as on a renderer with no subtitle support.
    frame = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', str(at), '-i', str(path),
                                     '-map', '0:v:0', '-frames:v', '1', '-pix_fmt', 'gray', '-f', 'rawvideo', '-'])
    return max(frame)


def test_cast_single_uses_timed_pixels_and_keeps_original_tracks(client, video, tmp_path):
    http, headers, store = client
    # The first (English) cue ends at 1.75 s. Only the selected French
    # track is visible at 2.3 s.
    ident, path = captioned_job(store, video, french=b'1\n00:00:02,000 --> 00:00:02,600\nBonjour\n')
    before = path.read_bytes()
    # The actual file can have tracks even on a download predating the subtitle index.
    store.update(ident, subtitle_status='unknown', subtitle_languages=[], subtitle_count=0)
    page = http.get('/vlc/jobs/' + ident).text
    assert 'Prepare with subtitles' in page and '1 · English' in page and '2 · French' in page
    url = '/api/jobs/' + ident + '/cast'
    assert http.post(url, json={'track':0}).status_code == 403
    for invalid in (None, -1, True, 8, '0', ['0']):
        assert http.post(url, json={'track':invalid}, headers=headers).status_code == 409
    assert http.post(url, json={'track':1}, headers=headers).status_code == 202
    state = wait_copy(http)
    assert state['state'] == 'ready' and state['count'] == 1 and state['track'] == 1, state
    playback = '/api/continuous/' + state['id'] + '.mp4'
    assert 'drawn into this copy' in http.get('/vlc/continuous/' + state['id']).text
    assert http.get(playback, headers={'Range':'bytes=0-15'}).status_code == 206
    copy = tmp_path/'tv.mp4'
    copy.write_bytes(http.get(playback).data)
    streams = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(copy)]))
    assert [s['codec_name'] for s in streams['streams'] if s['codec_type'] != 'data'] == ['h264', 'aac']
    assert brightest(copy, 1) < 35 and brightest(copy, 2.3) > 100 and brightest(copy, 2.8) < 35
    assert brightest(path, 2.3) < 35
    assert http.delete('/api/continuous/' + state['id'], headers=headers).status_code == 204
    assert http.get(playback).status_code == 404 and path.read_bytes() == before
    assert not list(store.root.glob('.mediahub-cast-*'))


def test_cast_without_a_track_cannot_silently_return_plain_video(client, video):
    http, headers, store = client
    job, path = saved(store)
    shutil.copyfile(video, path)
    assert 'Prepare with subtitles' not in http.get('/vlc/jobs/' + job['id']).text
    url = '/api/jobs/' + job['id'] + '/cast'
    assert http.post(url, json={'track':0}, headers=headers).status_code == 202
    state = wait_copy(http)
    assert state['state'] == 'failed' and 'Download again' in state['error']
    assert http.get('/api/continuous/' + state['id'] + '.mp4').status_code == 404
    assert path.read_bytes() == video.read_bytes()
    assert not list(store.root.glob('.mediahub-cast-*'))


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='FFmpeg required')
def test_continuous_visible_subtitles_follow_both_episodes(client, tmp_path):
    http, headers, store = client
    group, _ = create(client, count=2)
    jobs = store.batch_jobs(group)
    paths = [sample(store, job, 'black', '320x180', seconds=6) for job in jobs]
    body = {'ids':[j['id'] for j in jobs], 'track':0}
    assert http.post(f'/api/series/{group}/continuous', headers=headers, json=body).status_code == 202
    state = wait_copy(http)
    assert state['state'] == 'ready' and state['track'] == 0, state
    copy = tmp_path / 'double.mp4'
    copy.write_bytes(http.get('/api/continuous/' + state['id'] + '.mp4').data)
    assert has_start_buffer(copy)
    chapters = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_chapters', '-of', 'json', str(copy)]))
    assert [float(c['start_time']) for c in chapters['chapters']] == pytest.approx([0, 6], abs=.05)
    for offset in (0, 6):
        assert brightest(copy, offset + .3) > 100 and brightest(copy, offset + .8) < 35
    assert http.delete('/api/continuous/' + state['id'], headers=headers).status_code == 204
    assert all(p.exists() for p in paths)


@pytest.fixture
def growing_copy(client):
    http, _, store = client
    cast = http.application.extensions['cast']
    key = 'c' * 32
    cast.current = dict(id=key, state='preparing', collection='b' * 32, track=0,
                        first='Episode 1', last='Episode 2', title='', count=2, bytes=1000)
    cast.path = store.root / ('.mediahub-cast-' + key) / 'continuous.mp4'
    cast.path.parent.mkdir()
    # Simulate the box boundaries of the real FFmpeg output without depending
    # on how fast the CI machine encodes video.
    fragment = b'\x00\x00\x00\x08moof\x00\x00\x00\x0cmdatdata'
    cast.path.write_bytes(fragment * 3)
    yield cast, '/api/continuous/' + key + '.mp4'
    cast.close()


def test_play_while_preparing_waits_for_next_fragment_then_allows_seeking(client, growing_copy, monkeypatch):
    http, _, _ = client
    cast, url = growing_copy
    help_page = '/vlc/continuous/' + cast.current['id']
    prefix = cast.path.read_bytes()
    cast.path.write_bytes(prefix[:-1])
    assert not cast.status()['playable']
    assert http.get(url).status_code == http.get(help_page).status_code == 404
    cast.path.write_bytes(prefix)
    cast.current['track'] = None
    assert http.get(url).status_code == 404  # Never stream a faststart file being rewritten.
    cast.current['track'] = 0
    assert cast.status()['playable'] and 'while the rest prepares' in http.get(help_page).text
    head = http.head(url)
    assert head.status_code == 200 and 'Content-Length' not in head.headers
    response = http.get(url, headers={'Range':'bytes=0-'}, buffered=False)
    assert response.status_code == 200 and response.mimetype == 'video/mp4'
    assert response.headers['Accept-Ranges'] == 'none' and 'Content-Length' not in response.headers
    assert next(response.response) == prefix
    def finish(_delay):
        with cast.path.open('ab') as video:
            video.write(b'last bytes')
        cast.current['state'] = 'ready'
    monkeypatch.setattr('mediahub.cast.time', SimpleNamespace(sleep=finish))
    assert b''.join(response.response) == b'last bytes'
    response.close()
    seek = http.get(url, headers={'Range':f'bytes={len(prefix)}-'})
    assert seek.status_code == 206 and seek.data == b'last bytes'


def test_live_readers_release_on_disconnect_and_cancel(client, growing_copy):
    http, headers, _ = client
    cast, url = growing_copy
    first = http.get(url, buffered=False)
    second = http.get(url, buffered=False)
    assert first.status_code == second.status_code == 200
    assert http.get(url).status_code == 503
    first.close()
    replacement = http.get(url, buffered=False)
    assert replacement.status_code == 200
    assert next(replacement.response) == cast.path.read_bytes()
    assert http.delete('/api/continuous/' + cast.current['id'], headers=headers).status_code == 204
    assert list(replacement.response) == [] and http.get(url).status_code == 404
    second.close()
    replacement.close()
    assert not cast.path.exists()


def test_cast_with_subtitles_from_mobile_vlc_link(anime_ui, video):
    from test_anime_ui import wait
    driver, url, store = anime_ui
    ident, path = captioned_job(store, video)
    driver.cdp('Emulation.setDeviceMetricsOverride', width=360, height=800, deviceScaleFactor=1, mobile=True)
    driver.call('/url', {'url':url + '/vlc/jobs/' + ident + '#vlc-subtitles'})
    wait(driver, 'document.querySelector("#subtitle-cast button")')
    assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    driver.script('document.querySelector("#cast-track").value="1"; document.querySelector("#subtitle-cast button").click()')
    wait(driver, 'location.hash==="#library" && document.querySelector("#continuous-status .play-action")')
    assert driver.script('return currentCast.track') == 1
    assert 'visible subtitles' in driver.script('return document.querySelector("#continuous-status").textContent')
    driver.script('window.confirm=()=>true; document.querySelector("#continuous-status button").click()')
    wait(driver, 'document.querySelector("#continuous-status").hidden')
    assert path.exists() and not list(store.root.glob('.mediahub-cast-*'))


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='FFmpeg required')
def test_one_seekable_video_with_chapters_and_timed_subtitles(client, tmp_path):
    http, headers, store = client
    ident, _ = create(client, count=3)
    jobs = store.batch_jobs(ident)
    paths = [sample(store, jobs[i], color) for i,color in enumerate(('red','blue'))]
    sample(store, jobs[2], 'green', '128x64')
    url = f'/api/series/{ident}/continuous'
    selection = {'ids':[j['id'] for j in jobs[:2]]}
    result = http.post(url,headers=headers,json=selection)
    assert result.status_code == 202
    assert http.post(url,headers=headers,json=selection).status_code == 409
    state = wait_copy(http)
    assert state['state'] == 'ready', state
    key = state['id']
    video = f'/api/continuous/{key}.mp4'
    vlc = http.application.test_client()
    assert vlc.head(video).mimetype == 'video/mp4'
    assert video in vlc.get('/vlc/continuous/'+key).text
    data = vlc.get(video).data
    chunk = vlc.get(video, headers={'Range':'bytes=4-19'})
    assert chunk.status_code == 206 and chunk.data == data[4:20]
    copy = tmp_path/'verify.mp4'
    copy.write_bytes(data)
    info = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_chapters','-show_streams','-show_format','-of','json',str(copy)]))
    assert len(info['chapters']) == 2 and abs(float(info['format']['duration'])-2) < .1
    assert [s['codec_name'] for s in info['streams'][:3]] == ['h264','aac','mov_text']
    text = subprocess.check_output(['ffmpeg','-v','error','-i',str(copy),'-map','0:s','-f','srt','-']).decode()
    assert text.index('red') < text.index('blue') and '00:00:01,' in text
    frames = subprocess.check_output(['ffmpeg','-v','error','-i',str(copy),'-vf','scale=1:1','-pix_fmt','rgb24','-f','rawvideo','-'])
    assert frames[0] > 200 and frames[-1] > 200
    assert http.delete('/api/jobs/'+jobs[0]['id'],headers=headers).status_code == 204
    assert vlc.get(video).status_code == 404 and paths[1].is_file()
    assert not list(store.root.glob('.mediahub-cast-*'))
    assert http.post(url,headers=headers,json={'ids':[j['id'] for j in jobs[1:]]}).status_code == 202
    failure = wait_copy(http)
    assert failure['state'] == 'failed' and 'playlist' in failure['error']
    assert http.delete('/api/continuous/'+failure['id'],headers=headers).status_code == 204
    assert not list(store.root.glob('.mediahub-cast-*'))


def test_clean_abandoned_is_scoped(tmp_path):
    leftover = tmp_path/('.mediahub-cast-' + 'a'*32)
    leftover.mkdir()
    keep = tmp_path/'.mediahub-cast-keep'
    keep.mkdir()
    (leftover/'part0.mp4').symlink_to(keep)
    clean_abandoned(tmp_path)
    assert not leftover.exists() and keep.is_dir()


def test_mobile_collection_watch_continue_and_confirm_delete(anime_ui):
    driver, url, store = anime_ui
    from test_anime_ui import wait
    from test_vlc import batch
    group, jobs = batch(store)
    for job in jobs[:3]:
        saved(store, job)
    saved(store, title='Separate item')
    store.batch_action(group, 'cancel')
    driver.cdp('Emulation.setDeviceMetricsOverride', width=360, height=800, deviceScaleFactor=1, mobile=True)
    driver.call('/url', {'url':url+'#library'})
    wait(driver, 'document.querySelector(".series-card button")')
    assert driver.script('return document.querySelectorAll("#jobs .job").length') == 1
    driver.script('document.querySelector(".series-card button").click()')
    wait(driver, 'document.querySelectorAll("#jobs .job").length===5')
    assert driver.script('return location.hash') == '#library/'+group
    driver.script("document.querySelector('.job button[data-focus-key$=\":watched\"]').click()")
    wait(driver, 'document.querySelector(".watched")')
    assert jobs[1]['id'] in driver.script('return document.querySelector(".series-card .actions a").href')
    driver.script('document.querySelector(".series-card .actions button").click()')
    wait(driver, 'document.querySelector("#continuous-dialog").open')
    assert driver.script('return document.querySelector("#continuous-first").value') == '1'
    assert driver.script('return document.querySelector("#continuous-last").value') == '2'
    driver.script('document.querySelector("#close-continuous").click();document.querySelector(".series-management").open=true')
    assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    driver.script('window.confirm=()=>false; document.querySelector(".series-management .danger").click()')
    assert len(store.batch_jobs(group)) == 5
    driver.script('window.confirm=()=>true; document.querySelector(".series-management .danger").click()')
    wait(driver, 'document.querySelectorAll("#jobs .job").length===4')
    assert store.get(jobs[0]['id']) is None and store.get(jobs[1]['id'])
    driver.script('document.querySelector(".series-management .danger").click()')
    wait(driver, '!document.querySelector(".series-card") && document.querySelectorAll("#jobs .job").length===1')
    assert store.list()[0]['title'] == 'Separate item'
