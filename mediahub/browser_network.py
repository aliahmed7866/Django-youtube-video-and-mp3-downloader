"""Loopback SOCKS5 transport for Chromium. Dial only resolved public addresses."""
import select
import socket
import socketserver
import struct
import threading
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
    # Browsing only needs enough traffic to identify a clip. The downloader
    # takes over full-size transfers when a reusable source is found.
    remaining = 64 * 1024**2

    def __init__(self, page_port):
        self.ports = {80, 443, page_port}
        super().__init__(('127.0.0.1', 0), Tunnel)
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.slots = threading.BoundedSemaphore(24)
        self.failures = {}
        self.connections = 0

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
        if self.server.closed.is_set() or not self.server.slots.acquire(blocking=False):
            return
        try:
            self.connection.settimeout(5)
            version, methods = self.read_exact(2)
            if version != 5 or 0 not in self.read_exact(methods):
                return
            self.wfile.write(b'\x05\x00')
            version, command, _, kind = self.read_exact(4)
            if version != 5 or command != 1:
                return
            if kind == 3:
                host = self.read_exact(self.read_exact(1)[0]).decode('ascii')
            elif kind in (1, 4):
                family, length = (socket.AF_INET, 4) if kind == 1 else (socket.AF_INET6, 16)
                host = socket.inet_ntop(family, self.read_exact(length))
            else:
                return
            port, = struct.unpack('!H', self.read_exact(2))
            if port not in self.server.ports:
                self.server.failure(f'Browser connection blocked: unsupported destination port {port}.')
                return
            with dial_public(host, port) as remote:
                with self.server.lock:
                    self.server.connections += 1
                self.wfile.write(b'\x05\x00\x00\x01' + bytes(6))
                peers = (self.connection, remote)
                while not self.server.closed.is_set():
                    ready, _, _ = select.select(peers, [], [], 1)
                    for peer in ready:
                        data = peer.recv(65536)
                        if not data:
                            return
                        self.server.debit(len(data))
                        (remote if peer is self.connection else self.connection).sendall(data)
        except (OSError, ValueError) as exc:
            self.server.failure(f'Browser proxy: {type(exc).__name__}: {exc}')
        finally:
            self.server.slots.release()


@contextmanager
def public_proxy(page_port=None):
    with BrowserProxy(page_port) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1}, daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.closed.set()
            server.shutdown()
            thread.join()
            emit('network', f'Browser network summary: {server.connections} connections; {max(0, 64 * 1024**2 - server.remaining)} bytes; {sum(server.failures.values())} connection errors; budget exhausted={server.remaining < 0}.')
