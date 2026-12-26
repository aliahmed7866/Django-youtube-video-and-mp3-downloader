"""Deterministic regressions for player/candidate timing and bounded recovery."""
from types import SimpleNamespace
from contextlib import nullcontext

import pytest

from mediahub import browser_probe, browser_transfer
from mediahub.worker import friendly_error


PAGE = 'https://publisher.example.org/watch'
PLAYER = 'https://player.example.org/embed'
BACKUP = 'https://backup.example.org/embed'
CLIP = 'https://media.example.org/episode.mp4'


class Clock:
    def __init__(self):
        self.now = 100.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Driver:
    def __init__(self):
        self.stage = ''
        self.selected_server = None
        self.navigation = []

    def call(self, path, data=None, method='POST', **kwargs):
        if path == '/window':
            return 'main'
        if path == '/url':
            self.navigation.append(data['url'])
            return
        raise AssertionError(f'Unexpected driver command: {path}')


def state(url=PLAYER, **updates):
    value = dict(url=url, title='Demo episode', video={'element':'video'}, button=None,
                 servers=[], activeServers=[], skip=None, loaded=False, playing=True,
                 live=False, advertising=False, encrypted=False, locked=False,
                 duration=0, mediaDuration=None, readyState=0, src='', area=10000,
                 sourceKind='none', manifests=[], blocked=0, overlays=0, ready='complete',
                 challenge=False, mediaError=0, controlCount=0, playerKind='video')
    value.update(updates)
    return value


def manifest(url):
    return {'url':url, 'status':200, 'age':0}


def test_server_control_replacing_its_frame_returns_to_top(monkeypatch):
    player, server = ['outer','player'], ['outer']
    calls, scripts, changed = [], [], False

    def switch(driver, path):
        calls.append(path)
        if changed and path == server:
            raise RuntimeError('stale element reference')

    monkeypatch.setattr(browser_probe, 'switch_frame', switch)
    with browser_probe.server_navigation(SimpleNamespace(script=scripts.append), player, server):
        changed = True
    assert calls == [player,server,server,[]]
    assert scripts == ['window.__mediaHubServerSwitchUntil = performance.now() + 2000']


@pytest.fixture
def discovery(monkeypatch):
    clock, driver, switches, events = Clock(), Driver(), [], []
    monkeypatch.setattr(browser_probe, 'time', clock)
    monkeypatch.setattr(browser_probe, 'emit', lambda stage, message: events.append((stage,message)))
    monkeypatch.setattr(browser_probe, 'close_popups', lambda *args: None)
    monkeypatch.setattr(browser_probe, 'network_sources', lambda *args: None)
    monkeypatch.setattr(browser_probe, 'switch_frame', lambda *args: None)
    monkeypatch.setattr(browser_probe, 'press_play', lambda *args: None)
    monkeypatch.setattr(browser_probe, 'load_blob', lambda *args: 0)
    monkeypatch.setattr(browser_probe, 'server_navigation', lambda *args: nullcontext())

    def choose(_driver, _state, server, _path):
        switches.append((clock.now,server['key']))
        driver.selected_server = server['key']

    monkeypatch.setattr(browser_probe, 'choose_server', choose)

    def frames(make_player, *, servers=True):
        def inspect(_driver):
            root = state(PAGE, video=None, src='', area=0, playerKind='none')
            if servers:
                root['servers'] = [{'key':'backup', 'label':'Backup', 'kind':'button'}]
            return [([],root), ([{'element':'iframe'}],make_player(clock.now-100,driver))]
        monkeypatch.setattr(browser_probe, 'inspect_frames', inspect)

    return SimpleNamespace(clock=clock, driver=driver, switches=switches, events=events, frames=frames)


def test_late_ready_http_source_settles_before_switching_server(discovery, tmp_path):
    def player(elapsed, driver):
        if driver.selected_server:
            return state(BACKUP)
        return state(src=CLIP if elapsed >= 6 else '', loaded=elapsed >= 6,
                     sourceKind='http', readyState=4 if elapsed >= 6 else 0, mediaDuration=1390)
    discovery.frames(player)
    result = browser_probe.discover(discovery.driver, PAGE, tmp_path)
    assert result['source'] == CLIP and result['manifest'] is False
    assert discovery.switches == []
    assert 108 <= discovery.clock.now < 110
    assert discovery.driver.navigation == [PAGE]


@pytest.mark.parametrize('video, delay', [(True, 5), (False, 2)])
def test_caption_grace_is_bounded_and_skipped_for_audio(discovery, tmp_path, video, delay):
    discovery.frames(lambda elapsed, driver: state(src=CLIP, loaded=True, subtitleHint=True))
    result = browser_probe.discover(discovery.driver, PAGE, tmp_path, wait_for_subtitles=video)
    assert discovery.clock.now == 100 + delay and discovery.switches == []
    assert result['source'] == CLIP and not result['subtitle_candidates']


def test_late_english_track_replaces_earlier_player_snapshot(discovery, tmp_path):
    def player(elapsed, driver):
        language = 'fr' if elapsed < 3.5 else 'en'
        return state(src=CLIP, loaded=True, subtitleHint=True, subtitles=[
            {'url': f'https://media.example.org/{language}.vtt', 'language': language}])
    discovery.frames(player)
    result = browser_probe.discover(discovery.driver, PAGE, tmp_path)
    assert [item['language'] for item in result['subtitle_candidates']] == ['en']
    assert discovery.clock.now == 103.5


def test_server_wait_starts_when_delayed_player_can_first_be_activated(discovery, tmp_path):
    def player(elapsed, driver):
        if driver.selected_server:
            return state(BACKUP, src=CLIP, loaded=True)
        if elapsed < 2:
            return state(video=None, playing=False)
        # Six seconds after the first Play, eight seconds after navigation.
        return state(playing=elapsed >= 8, src=CLIP if elapsed >= 8 else '', loaded=elapsed >= 8)

    discovery.frames(player)
    assert browser_probe.discover(discovery.driver, PAGE, tmp_path)['source'] == CLIP
    assert discovery.switches == []


def test_slow_frame_scan_crossing_switch_time_gets_one_fresh_check(discovery, tmp_path):
    def player(elapsed, driver):
        if driver.selected_server:
            return state(BACKUP, src=CLIP, loaded=True)
        if elapsed == 6.75:
            discovery.clock.sleep(.75)
        return state(src=CLIP if elapsed >= 7 else '', loaded=elapsed >= 7)

    discovery.frames(player)
    assert browser_probe.discover(discovery.driver, PAGE, tmp_path)['source'] == CLIP
    assert discovery.switches == []


def test_invalid_manifest_tries_second_candidate_in_same_player(discovery, tmp_path):
    bad, good = 'https://media.example.org/not-a-playlist.m3u8', 'https://media.example.org/good.m3u8'
    discovery.frames(lambda elapsed, driver: state(manifests=[manifest(bad),manifest(good)]))
    attempts = []
    def select(result):
        attempts.append(result['source'])
        if result['source'] == bad:
            raise browser_transfer.InvalidManifestError('Invalid media playlist: response is JSON.')
        return {**result, 'source':'files', 'paths':['saved-track']}
    result = browser_probe.discover(discovery.driver, PAGE, tmp_path, select=select)
    assert result['source'] == 'files' and result['paths'] == ['saved-track']
    assert attempts == [bad,good]
    assert discovery.switches == []


def test_invalid_manifest_moves_to_untried_server_without_reloading_page(discovery, tmp_path):
    bad = 'https://media.example.org/bad.m3u8'
    def player(elapsed, driver):
        if driver.selected_server:
            return state(BACKUP, src=CLIP, loaded=True, sourceKind='http', readyState=4)
        return state(manifests=[manifest(bad)])
    discovery.frames(player)
    attempts = []
    def select(result):
        attempts.append(result['source'])
        if result['manifest']:
            raise browser_transfer.InvalidManifestError('Invalid media playlist: no HLS header.')
        return result
    result = browser_probe.discover(discovery.driver, PAGE, tmp_path, select=select)
    assert result['source'] == CLIP
    assert attempts == [bad,CLIP]
    assert [key for _,key in discovery.switches] == ['backup']
    assert discovery.driver.navigation == [PAGE]
    assert discovery.clock.now < 135


def test_rejected_url_is_not_retried_until_discovery_times_out(discovery, tmp_path):
    bad = 'https://media.example.org/repeated.m3u8'
    discovery.frames(lambda elapsed, driver: state(manifests=[manifest(bad)]), servers=False)
    attempts = []
    def select(result):
        attempts.append(result['source'])
        raise browser_transfer.InvalidManifestError('Invalid media playlist: unexpected content.')
    with pytest.raises(ValueError):
        browser_probe.discover(discovery.driver, PAGE, tmp_path, select=select)
    assert attempts == [bad]
    assert discovery.clock.now <= 135.25


def test_candidate_recovery_stops_after_six_distinct_urls(discovery, tmp_path):
    urls = [f'https://media.example.org/bad-{i}.m3u8' for i in range(8)]
    discovery.frames(lambda elapsed, driver: state(manifests=[manifest(url) for url in urls]), servers=False)
    attempts = []
    def select(result):
        attempts.append(result['source'])
        raise browser_transfer.InvalidManifestError('Invalid media playlist: unexpected content.')
    with pytest.raises(ValueError):
        browser_probe.discover(discovery.driver, PAGE, tmp_path, select=select)
    assert attempts == urls[:6]
    assert discovery.clock.now <= 135.25


def test_manifest_read_time_does_not_exhaust_remaining_discovery(discovery, tmp_path):
    urls = [f'https://media.example.org/playlist-{i}.m3u8' for i in range(3)]
    discovery.frames(lambda elapsed, driver: state(manifests=[manifest(url) for url in urls]), servers=False)
    attempts = []
    def select(result):
        attempts.append(result['source'])
        if result['source'] != urls[-1]:
            discovery.clock.sleep(18)  # A bounded browser response read.
            raise browser_transfer.InvalidManifestError('Invalid media playlist: unexpected content.')
        return result
    result = browser_probe.discover(discovery.driver, PAGE, tmp_path, select=select)
    assert result['source'] == urls[-1] and attempts == urls
    assert 140 <= discovery.clock.now < 145


@pytest.mark.parametrize('reason', ['Media request rejected (HTTP 403).', 'This video uses DRM.',
                                    'Browser media transfer exceeded its 1800s limit.'])
def test_terminal_transfer_failure_does_not_try_another_candidate(discovery, tmp_path, reason):
    urls = ['https://media.example.org/first.m3u8','https://media.example.org/second.m3u8']
    discovery.frames(lambda elapsed, driver: state(manifests=[manifest(url) for url in urls]))
    attempts = []
    def select(result):
        attempts.append(result['source'])
        raise ValueError(reason)
    with pytest.raises(ValueError) as error:
        browser_probe.discover(discovery.driver, PAGE, tmp_path, select=select)
    assert str(error.value) == reason
    assert attempts == urls[:1] and discovery.switches == []


def test_disappeared_candidate_does_not_block_server_fallback(discovery, tmp_path):
    transient = 'https://media.example.org/transient.mp4'
    def player(elapsed, driver):
        if driver.selected_server:
            return state(BACKUP, src=CLIP, loaded=True, sourceKind='http', readyState=4)
        visible = 6 <= elapsed < 6.5
        return state(src=transient if visible else '', loaded=visible, sourceKind='http')
    discovery.frames(player)
    result = browser_probe.discover(discovery.driver, PAGE, tmp_path)
    assert result['source'] == CLIP
    assert [key for _,key in discovery.switches] == ['backup']
    assert discovery.clock.now < 112


@pytest.mark.parametrize('technical', [
    'Browser media transfer failed: [generic] master: Response data has no m3u header; please report this issue.',
    'No valid media manifest after rejecting 3 candidate(s) and trying 2 alternative servers. Try another episode source.',
])
def test_invalid_playlist_error_points_to_source_and_diagnostics(technical):
    message = friendly_error('Earlier browser request: HTTP 403\nERROR: ' + technical)
    assert 'invalid video playlist' in message.lower()
    assert 'source' in message.lower() and 'diagnostics' in message.lower()
    assert 'update yt-dlp' not in message.lower()
