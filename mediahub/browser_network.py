"""Loopback SOCKS5 transport for Chromium. Dial only resolved public addresses."""
import select
import socket
import socketserver
import struct
import threading
import time
from contextlib import contextmanager

from .links import public_ip
from .diagnostics import emit


def dial_public(host, port):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses or not all(public_ip(addr[4][0]) for addr in addresses):
        raise OSError('Private network destination')
    last_error = None
    for family, kind, proto, _, address in addresses:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(4)
            sock.connect(address)
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
    raise last_error


class BrowserProxy(socketserver.ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = 64
    # Browsing only needs enough traffic to identify a clip. The downloader
    # takes over full-size transfers when a reusable source is found.
    remaining = 64 * 1024**2

    def __init__(self, page_port, max_connections=64, slot_timeout=8, idle_timeout=15):
        self.budget = self.remaining
        self.ports = {80, 443, page_port}
        super().__init__(('127.0.0.1', 0), Tunnel)
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.slots = threading.BoundedSemaphore(max_connections)
        self.handlers = threading.BoundedSemaphore(max_connections + 32)
        self.slot_timeout, self.idle_timeout = slot_timeout, idle_timeout
        self.failures = {}
        self.connections = 0
        self.waiting = self.active = self.peak = self.idle_closed = 0

    def process_request(self, request, client_address):
        if not self.handlers.acquire(blocking=False):
            self.failure('Browser proxy handler capacity exhausted; connection rejected.')
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.handlers.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.handlers.release()

    def failure(self, message):
        with self.lock:
            count = self.failures.get(message, 0) + 1
            self.failures[message] = count
        if count <= 2:
            emit('network', message)

    def debit(self, size):
        with self.lock:
            self.remaining -= size
            if self.remaining < 0:
                self.closed.set()
                raise OSError('Browser traffic budget reached')

    def allow_media_transfer(self, size):
        with self.lock:
            self.budget += size
            self.remaining += size


class Tunnel(socketserver.StreamRequestHandler):
    rbufsize = 0

    def read_exact(self, count):
        buf = bytearray()
        while len(buf) < count:
            chunk = self.rfile.read(count - len(buf))
            if not chunk:
                raise OSError('Closed connection')
            buf.extend(chunk)
        return bytes(buf)

    def handle(self):
        if self.server.closed.is_set():
            self.server.failure('Browser proxy already closed; connection rejected.')
            return
        acquired, connected = False, False
        target, phase = 'unknown destination', 'SOCKS handshake'
        try:
            self.connection.settimeout(5)
            version, methods = self.read_exact(2)
            if version != 5 or 0 not in self.read_exact(methods):
                self.server.failure('Browser proxy rejected unsupported SOCKS authentication.')
                self.wfile.write(b'\x05\xff')
                return
            self.wfile.write(b'\x05\x00')
            version, command, _, kind = self.read_exact(4)
            if version != 5 or command != 1:
                self.server.failure('Browser proxy rejected unsupported SOCKS command.')
                self.reject(7)
                return
            if kind == 3:
                host = self.read_exact(self.read_exact(1)[0]).decode('ascii')
            elif kind in (1, 4):
                family, length = (socket.AF_INET, 4) if kind == 1 else (socket.AF_INET6, 16)
                host = socket.inet_ntop(family, self.read_exact(length))
            else:
                self.server.failure('Browser proxy rejected unsupported SOCKS address type.')
                self.reject(8)
                return
            port, = struct.unpack('!H', self.read_exact(2))
            target = f'{host}:{port}'
            if port not in self.server.ports:
                self.server.failure(f'Browser connection blocked: unsupported destination port {port}.')
                self.reject(2)
                return
            phase = 'waiting for connection slot'
            with self.server.lock:
                self.server.waiting += 1
            try:
                acquired = self.server.slots.acquire(timeout=self.server.slot_timeout)
            finally:
                with self.server.lock:
                    self.server.waiting -= 1
            if not acquired or self.server.closed.is_set():
                self.server.failure(f'Browser proxy capacity wait expired or proxy closed for {target}.')
                self.reject(1)
                return
            phase = 'DNS/connect'
            with dial_public(host, port) as remote:
                with self.server.lock:
                    self.server.connections += 1
                    self.server.active += 1
                    self.server.peak = max(self.server.peak, self.server.active)
                connected = True
                self.wfile.write(b'\x05\x00\x00\x01' + bytes(6))
                phase = 'relay'
                peers = (self.connection, remote)
                last_io = time.monotonic()
                while not self.server.closed.is_set():
                    ready, _, _ = select.select(peers, [], [], 1)
                    if not ready and time.monotonic() - last_io >= self.server.idle_timeout:
                        with self.server.lock:
                            self.server.idle_closed += 1
                        return
                    for peer in ready:
                        data = peer.recv(65536)
                        if not data:
                            return
                        self.server.debit(len(data))
                        (remote if peer is self.connection else self.connection).sendall(data)
                        last_io = time.monotonic()
        except (OSError, ValueError) as exc:
            self.server.failure(f'Browser proxy {phase} for {target}: {type(exc).__name__}: {exc}')
            if phase != 'relay':
                try:
                    self.reject(1)
                except OSError:
                    pass
        finally:
            if connected:
                with self.server.lock:
                    self.server.active -= 1
            if acquired:
                self.server.slots.release()

    def reject(self, code):
        self.wfile.write(bytes((5, code, 0, 1)) + bytes(6))


@contextmanager
def public_proxy_server(page_port=None):
    with BrowserProxy(page_port) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.closed.set()
            server.shutdown()
            thread.join()
            emit('network', f'Browser network summary: {server.connections} connections; peak active={server.peak}; idle connections closed={server.idle_closed}; {max(0, server.budget - server.remaining)} bytes; {sum(server.failures.values())} connection errors; budget exhausted={server.remaining < 0}.')


@contextmanager
def public_proxy(page_port=None):
    with public_proxy_server(page_port) as server:
        yield server.server_address[1]
