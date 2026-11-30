from contextlib import contextmanager
import json
import socket
import socketserver
import struct
import threading
import time

import pytest

from mediahub import browser_network
from mediahub.browser_probe import Driver, network_sources, frame_manifest_sources


def read_exact(sock, size):
    data = b''
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise OSError('SOCKS connection closed')
        data += chunk
    return data


def connect(port, host='player.example.org', destination=443):
    sock = socket.create_connection(('127.0.0.1', port), timeout=4)
    try:
        sock.sendall(b'\x05\x01\x00')
        assert read_exact(sock, 2) == b'\x05\x00'
        name = host.encode()
        sock.sendall(b'\x05\x01\x00\x03' + bytes([len(name)]) + name + struct.pack('!H', destination))
        response = read_exact(sock, 10)
        if response[1]:
            raise OSError(f'SOCKS response {response[1]}')
        return sock
    except BaseException:
        sock.close()
        raise


@pytest.fixture
def echo(monkeypatch):
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            while data := self.request.recv(1024):
                self.request.sendall(data)
    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
    with Server(('127.0.0.1', 0), Handler) as backend:
        thread = threading.Thread(target=backend.serve_forever, daemon=True)
        thread.start()
        original = browser_network.dial_public
        monkeypatch.setattr(browser_network, 'dial_public', lambda host, port:
                            socket.create_connection(backend.server_address) if host == 'player.example.org' else original(host, port))
        yield
        backend.shutdown()
        thread.join()


@contextmanager
def proxy(**kwargs):
    with browser_network.BrowserProxy(None, **kwargs) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.closed.set()
            server.shutdown()
            thread.join()


def test_more_than_24_browser_connections_can_transfer(echo):
    with proxy() as server:
        clients = []
        try:
            for _ in range(30):
                clients.append(connect(server.server_address[1]))
            for client in clients:
                client.sendall(b'player')
                assert read_exact(client, 6) == b'player'
            assert server.peak == 30 and not server.failures
        finally:
            for client in clients:
                client.close()


def test_capacity_waits_for_a_slot_instead_of_dropping_document(echo):
    with proxy(max_connections=1, slot_timeout=2) as server:
        first = connect(server.server_address[1])
        result = []
        def next_document():
            try:
                with connect(server.server_address[1]) as client:
                    client.sendall(b'page')
                    result.append(read_exact(client, 4))
            except Exception as exc:
                result.append(exc)
        waiting = threading.Thread(target=next_document)
        waiting.start()
        deadline = time.monotonic() + 2
        while not server.waiting and time.monotonic() < deadline:
            time.sleep(.01)
        assert server.waiting == 1
        first.close()
        waiting.join(timeout=4)
        assert result == [b'page'] and not server.failures


def test_capacity_rejections_are_reported_and_slots_recover(echo, capsys):
    with proxy(max_connections=1, slot_timeout=.05) as server:
        first = connect(server.server_address[1])
        with pytest.raises(OSError, match='SOCKS response 1'):
            connect(server.server_address[1])
        assert sum(server.failures.values()) == 1
        assert 'player.example.org:443' in capsys.readouterr().err
        first.close()
        with connect(server.server_address[1]) as recovered:
            recovered.sendall(b'ok')
            assert read_exact(recovered, 2) == b'ok'


def test_idle_connections_release_capacity(echo):
    with proxy(max_connections=1, slot_timeout=3, idle_timeout=.05) as server:
        with connect(server.server_address[1]) as unused:
            with connect(server.server_address[1]) as next_client:
                assert unused.recv(1) == b''
                next_client.sendall(b'ok')
                assert read_exact(next_client, 2) == b'ok'
        assert server.idle_closed >= 1


def test_proxy_still_rejects_private_destinations_and_other_ports(echo):
    with proxy() as server:
        with pytest.raises(OSError, match='SOCKS response 1'):
            connect(server.server_address[1], '127.0.0.1')
        with pytest.raises(OSError, match='SOCKS response 2'):
            connect(server.server_address[1], destination=22)
        assert server.connections == 0 and sum(server.failures.values()) == 2


def test_network_failure_identifies_host_and_frame_without_query(capsys, monkeypatch):
    driver = Driver(12345)
    events = [
        {'method': 'Network.requestWillBeSent', 'params': {'requestId': 'document-1', 'frameId': 'frame-2',
            'request': {'url': 'https://player.example.org/embed?token=hidden', 'headers': {}, 'method': 'GET'}}},
        {'method': 'Network.loadingFailed', 'params': {'requestId': 'document-1', 'type': 'Document',
            'errorText': 'net::ERR_SOCKS_CONNECTION_FAILED'}},
    ]
    monkeypatch.setattr(driver, 'call', lambda *args: [{'message': json.dumps({'message': event})} for event in events])
    network_sources(driver, {}, {}, {})
    log = capsys.readouterr().err
    assert 'player.example.org' in log and 'frame-2' in log and 'Document' in log
    assert 'token' not in log and 'hidden' not in log
    driver.http.close()


def test_frame_manifests_exclude_old_ads_rejections_and_private_urls(monkeypatch):
    monkeypatch.setattr('mediahub.browser_probe.time.monotonic', lambda: 100)
    root = 'https://player.example.org/embed'
    entries = [
        ('https://cdn.example.org/ok.m3u8', 2, 200),
        ('https://cdn.example.org/opaque.mpd', 2, 0),
        ('https://cdn.example.org/advert.m3u8', 20, 200),
        ('https://cdn.example.org/refused.m3u8', 1, 403),
        ('https://cdn.example.org/missing.m3u8', 1, 404),
        ('https://cdn.example.org/denied.m3u8', 1, 0),
        ('http://127.0.0.1/private.m3u8', 1, 200),
        ('https://user:secret@cdn.example.org/file.m3u8', 1, 200),
    ]
    state = {'url': root, 'manifests': [dict(url=u, age=a, status=s) for u,a,s in entries]}
    requests = {}
    found = frame_manifest_sources(state, requests, {'https://cdn.example.org/denied.m3u8':403}, 90)
    assert set(found) == {'https://cdn.example.org/ok.m3u8', 'https://cdn.example.org/opaque.mpd'}
    assert all(value == (root, root) for value in requests.values())


def test_fetch_manifest_http_rejection_is_recorded(monkeypatch):
    driver = Driver(12345)
    url = 'https://cdn.example.org/denied.m3u8'
    event = {'method':'Network.responseReceived', 'params':{'type':'Fetch',
        'response':{'url':url,'status':403,'mimeType':'text/html'}}}
    monkeypatch.setattr(driver, 'call', lambda *args: [{'message':json.dumps({'message':event})}])
    sources, denied = {}, {}
    network_sources(driver, sources, {}, denied)
    assert denied == {url:403} and not sources
    driver.http.close()
