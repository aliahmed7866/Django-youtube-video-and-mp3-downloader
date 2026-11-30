import base64

import pytest
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import HTTPError, TransportError, UnsupportedRequest

from mediahub import browser_transfer
from mediahub.browser_network import BrowserProxy


class Driver:
    def __init__(self, chunks, status=200):
        self.chunks = iter(chunks)
        self.status = status
        self.opened = self.cancelled = None

    def call(self, path, data, **kwargs):
        if path == '/timeouts':
            return
        operation, ident, options = data['args']
        if operation == 'open':
            self.opened = options
            return {'status':self.status, 'url':options['url'], 'headers':{'content-type':'video/mp2t'}}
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
