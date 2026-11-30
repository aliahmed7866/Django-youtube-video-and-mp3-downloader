import base64

import pytest
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import HTTPError, TransportError, UnsupportedRequest

from mediahub import browser_transfer
from mediahub.browser_network import BrowserProxy


class Driver:
    def __init__(self, chunks, status=200, headers=None, final_url=None):
        self.chunks = iter(chunks)
        self.status = status
        self.headers = headers or {'content-type':'video/mp2t'}
        self.final_url = final_url
        self.opens = 0
        self.opened = self.cancelled = None

    def script(self, script):
        return None

    def call(self, path, data, **kwargs):
        if path == '/timeouts':
            return
        operation, ident, options = data['args']
        if operation == 'open':
            self.opened = options
            self.opens += 1
            return {'status':self.status, 'url':self.final_url or options['url'], 'headers':self.headers}
        if operation == 'close':
            self.cancelled = ident
            return {}
        if operation == 'close_all':
            self.cancelled = 'all'
            assert kwargs['timeout'] == 2
            return {}
        chunk = next(self.chunks, b'')
        return {'data':base64.b64encode(chunk).decode(), 'done':not chunk}


def test_browser_response_streams_and_aborts_on_close():
    driver = Driver([b'abcd', b'efgh'])
    transport = browser_transfer.BrowserTransport(driver)
    response = transport.send(Request('https://media.example.org/segment', headers={
        'Range':'bytes=0-7','Origin':'https://forged.example.org','Cookie':'private', 'User-Agent':'fake'}))
    assert driver.opened['headers'] == {'Range':'bytes=0-7'}
    assert response.read(3) == b'abc'
    assert response.read() == b'defgh'
    assert transport.received == 8
    response.close()
    assert driver.cancelled == '1' and not transport.active


@pytest.mark.parametrize('url', ['http://127.0.0.1/x', 'https://name:password@media.example.org/x', 'file:///tmp/x'])
def test_browser_transport_rejects_private_credentials_and_file_urls(url):
    driver = Driver([])
    transport = browser_transfer.BrowserTransport(driver)
    with pytest.raises(UnsupportedRequest):
        transport.send(Request(url))
    assert driver.opened is None


def test_browser_transfer_limits_bytes_metadata_and_time(monkeypatch):
    for limit in ('MAX_BYTES', 'READ_ALL_LIMIT'):
        with monkeypatch.context() as patch:
            patch.setattr(browser_transfer, limit, 3)
            transport = browser_transfer.BrowserTransport(Driver([b'abcd']))
            response = transport.send(Request('https://media.example.org/data'))
            with pytest.raises(TransportError, match='limit'):
                response.read()
            transport.close()
            assert not transport.active
    transport = browser_transfer.BrowserTransport(Driver([]))
    transport.deadline = -1
    with pytest.raises(TransportError, match='1800s'):
        transport.send(Request('https://media.example.org/data'))
    assert transport.driver.opened is None


def test_browser_http_refusal_preserves_status_and_closes_response():
    transport = browser_transfer.BrowserTransport(Driver([b'Forbidden'], status=403))
    with pytest.raises(HTTPError) as error:
        transport.send(Request('https://media.example.org/data'))
    assert error.value.status == 403
    transport.close()
    assert not transport.active
    assert transport.driver.cancelled == 'all'


def test_transfer_budget_preserves_traffic_already_consumed():
    with BrowserProxy(None) as proxy:
        proxy.debit(100)
        before = proxy.remaining
        proxy.allow_media_transfer(1024)
        assert proxy.remaining == before + 1024
        assert proxy.budget - proxy.remaining == 100
        with pytest.raises(OSError, match='budget'):
            proxy.debit(proxy.remaining + 1)
        assert proxy.closed.is_set()


@pytest.mark.parametrize('body,kind,mime', [
    (b'#EXTM3U\n#EXT-X-ENDLIST\n', 'hls', 'application/vnd.apple.mpegurl'),
    (b'<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011"/>', 'dash', 'application/dash+xml'),
])
def test_manifest_preflight_reuses_valid_bytes_and_redirect_base(body, kind, mime):
    original = 'https://media.example.org/master.m3u8'
    redirected = 'https://cdn.example.org/rendition/master.m3u8'
    driver = Driver([body], headers={'content-type':'text/plain'}, final_url=redirected)
    transport = browser_transfer.BrowserTransport(driver)
    assert transport.validate_manifest(original) == kind
    assert driver.opens == 1 and transport.received == len(body) and not transport.active
    for address in (original, redirected, original):
        response = transport.send(Request(address))
        assert response.url == redirected and response.read() == body
        assert response.headers['Content-Type'] == mime
        response.close()
    assert driver.opens == 1 and transport.requests == 1
    transport.deadline = -1
    with pytest.raises(TransportError, match='1800s'):
        transport.send(Request(original))
    transport.close()


@pytest.mark.parametrize('body,detected', [
    (b'<html><body>Server temporarily unavailable</body></html>', 'html'),
    (b'{"url":"https://secret.example.org/private?token=hidden"}', 'json'),
    (b'\0\1wrapped media', 'binary'),
    (b'', 'empty'),
    (b'#EXTM3Uwrong\n', 'text'),
])
def test_invalid_manifest_is_recoverable_and_logs_only_metadata(body, detected, capsys):
    transport = browser_transfer.BrowserTransport(Driver([body]))
    with pytest.raises(browser_transfer.InvalidManifestError, match=f'returned {detected}'):
        transport.validate_manifest('https://media.example.org/master.m3u8?token=hidden')
    assert not transport.active and not transport.manifest_cache
    log = capsys.readouterr().err
    assert f'content={detected}' in log and 'HTTP 200' in log
    assert 'hidden' not in log and 'private' not in log and 'wrapped media' not in log


@pytest.mark.parametrize('body,expected', [
    (b'<html>Verify you are human</html>', 'verification'),
    (b'{"message":"sign in to watch"}', 'login'),
])
def test_verification_and_access_responses_remain_terminal(body, expected):
    transport = browser_transfer.BrowserTransport(Driver([body]))
    with pytest.raises(ValueError, match=expected) as error:
        transport.validate_manifest('https://media.example.org/master.m3u8')
    assert not isinstance(error.value, browser_transfer.InvalidManifestError)
    assert not transport.active


def test_invalid_preflight_does_not_make_output_directory_and_shared_transport_survives(tmp_path):
    driver = Driver([b'{"error":"not a playlist"}'])
    transport = browser_transfer.BrowserTransport(driver)
    with pytest.raises(browser_transfer.InvalidManifestError):
        browser_transfer.download_manifest(driver, 'https://media.example.org/bad.m3u8', 'video', '720', tmp_path, transport)
    assert list(tmp_path.iterdir()) == [] and not transport.closing and not transport.active
    body = b'#EXTM3U\n#EXT-X-ENDLIST\n'
    driver.chunks = iter([body])
    transport.validate_manifest('https://media.example.org/good.m3u8')
    assert transport.requests == 2 and transport.received > len(body)
    transport.close()


def test_bad_nested_playlist_cleans_attempt_and_shared_budgets_are_not_reset(tmp_path, monkeypatch):
    from yt_dlp.utils import DownloadError
    body = b'#EXTM3U\n#EXT-X-ENDLIST\n'
    driver = Driver([body])
    transport = browser_transfer.BrowserTransport(driver)
    original_deadline = transport.deadline
    def fail(source, kind, quality, directory, ydl_type):
        (directory / 'partial').write_bytes(b'partial')
        raise DownloadError('Response data has no m3u header')
    monkeypatch.setattr(browser_transfer, 'fetch', fail)
    with pytest.raises(browser_transfer.InvalidManifestError):
        browser_transfer.download_manifest(driver, 'https://media.example.org/master.m3u8', 'video', '720', tmp_path, transport)
    assert list(tmp_path.iterdir()) == []
    assert transport.deadline == original_deadline and transport.requests == 1 and transport.received == len(body)
    assert not transport.closing and not transport.active
    paths_seen = []
    def succeed(source, kind, quality, directory, ydl_type):
        paths_seen.append(directory)
        path = directory / 'source'; path.write_bytes(b'media')
        return 'Title', [path]
    monkeypatch.setattr(browser_transfer, 'fetch', succeed)
    for i in range(2):
        driver.chunks = iter([body])
        paths = browser_transfer.download_manifest(driver, f'https://media.example.org/good{i}.m3u8', 'video', '720', tmp_path, transport)
        assert paths[0].read_bytes() == b'media'
    assert len(set(paths_seen)) == 2 and transport.requests == 3
    assert transport.received == len(body) * 3 and transport.deadline == original_deadline
    transport.close()


@pytest.mark.parametrize('status', [401, 402, 403])
def test_manifest_preflight_http_refusal_is_terminal(tmp_path, status):
    driver = Driver([b'Forbidden'], status=status)
    with pytest.raises(ValueError, match=str(status)) as error:
        browser_transfer.download_manifest(driver, 'https://media.example.org/master.m3u8', 'video', '720', tmp_path)
    assert not isinstance(error.value, browser_transfer.InvalidManifestError)
    assert list(tmp_path.iterdir()) == [] and driver.cancelled == 'all'


@pytest.mark.parametrize('message', ['This video uses DRM.', 'Browser media exceeds the 2 GB download limit.'])
def test_manifest_download_protection_and_budget_errors_are_terminal(tmp_path, monkeypatch, message):
    driver = Driver([b'#EXTM3U\n#EXT-X-ENDLIST\n'])
    def fail(*args, **kwargs):
        raise ValueError(message)
    monkeypatch.setattr(browser_transfer, 'fetch', fail)
    with pytest.raises(ValueError) as error:
        browser_transfer.download_manifest(driver, 'https://media.example.org/master.m3u8', 'video', '720', tmp_path)
    assert not isinstance(error.value, browser_transfer.InvalidManifestError)
    assert message in str(error.value) and list(tmp_path.iterdir()) == []
