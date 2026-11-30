"""Use a live anonymous player's Fetch transport for its HLS/DASH download."""
import base64
import io
import time
from contextlib import suppress
from pathlib import Path

from requests import RequestException
from yt_dlp import YoutubeDL
from yt_dlp.globals import plugin_dirs
from yt_dlp.networking import RequestHandler, Response
from yt_dlp.networking.exceptions import HTTPError, RequestError, TransportError, UnsupportedRequest
from yt_dlp.utils import DownloadError

from .diagnostics import emit
from .links import public_page
from .public_download import MAX_BYTES, PublicYoutubeDL, fetch

SCRIPT = Path(__file__).with_name('browser_fetch.js').read_text()
READ_ALL_LIMIT = 8 * 1024**2


class BrowserBody(io.RawIOBase):
    def __init__(self, transport, ident):
        self.transport, self.ident = transport, ident
        self.buffer = bytearray()
        self.eof = False
        transport.active.add(self)

    def readable(self):
        return True

    def read(self, size=-1):
        if self.closed:
            raise ValueError('Media response is closed.')
        if size == 0:
            return b''
        whole = size is None or size < 0
        target = READ_ALL_LIMIT + 1 if whole else min(size, 128 * 1024)
        while not self.eof and len(self.buffer) < target:
            reply = self.transport.call('read', self.ident)
            if len(reply['data']) > 4 * ((128 * 1024 + 2) // 3):
                raise TransportError('Browser returned an oversized media chunk.')
            chunk = base64.b64decode(reply['data'], validate=True)
            self.transport.received += len(chunk)
            if self.transport.received > MAX_BYTES:
                raise TransportError('Browser media exceeds the 2 GB download limit.')
            self.buffer.extend(chunk)
            self.eof = reply['done']
            if whole and len(self.buffer) > READ_ALL_LIMIT:
                raise TransportError('Browser manifest or metadata exceeds the 8 MB limit.')
        count = len(self.buffer) if whole else min(len(self.buffer), target)
        data = bytes(self.buffer[:count])
        del self.buffer[:count]
        return data

    def close(self):
        if not self.closed:
            if not self.transport.closing:
                with suppress(Exception):
                    self.transport.call('close', self.ident, check_limit=False)
            self.transport.active.discard(self)
            self.buffer.clear()
        super().close()


class BrowserTransport:
    def __init__(self, driver):
        self.driver = driver
        self.deadline = time.monotonic() + 1800
        self.received = self.requests = 0
        self.heartbeat = time.monotonic()
        self.active = set()
        self.closing = False
        driver.call('/timeouts', {'script': 20000})

    def call(self, operation, ident, options=None, check_limit=True):
        if check_limit and time.monotonic() > self.deadline:
            raise TransportError('Browser media transfer exceeded its 1800s limit.')
        if time.monotonic() - self.heartbeat >= 10:
            emit('download', f'Browser media transfer active; requests={self.requests}; bytes={self.received}.')
            self.heartbeat = time.monotonic()
        try:
            reply = self.driver.call('/execute/async', {'script': SCRIPT, 'args': [operation, ident, options]},
                                     timeout=2 if operation in ('close', 'close_all') else 25)
        except (ValueError, RuntimeError, RequestException) as exc:
            raise TransportError('Browser media session could not finish the request.') from exc
        if reply.get('error'):
            raise TransportError(reply['error'])
        return reply

    def send(self, request):
        try:
            url = public_page(request.url)
        except ValueError as exc:
            raise UnsupportedRequest('Only public Internet destinations can be downloaded; credential URLs are not accepted.') from exc
        if request.method not in ('GET', 'HEAD') or request.data is not None:
            raise UnsupportedRequest('Browser media transport accepts only GET and HEAD.')
        self.requests += 1
        if self.requests > 10000:
            raise TransportError('Browser media request limit reached.')
        ident = str(self.requests)
        # The browser supplies its own Origin, Referer, UA and cookies. Only
        # range/accept hints from the media downloader are needed here.
        headers = {k: v for k, v in request.headers.items() if k.lower() in ('range', 'accept')}
        result = self.call('open', ident, {'url': url, 'method': request.method, 'headers': headers})
        body = BrowserBody(self, ident)
        try:
            public_page(result['url'])
            headers = {k:v for k,v in result['headers'].items() if k.lower() not in ('content-encoding', 'content-length')}
            # Fetch has already decoded the body. Content-Encoding can be hidden
            # by CORS while compressed Content-Length is exposed: omit both.
            response = Response(body, result['url'], headers, status=result['status'])
        except Exception:
            body.close()
            raise
        if result['status'] >= 400:
            raise HTTPError(response)
        return response

    def close(self):
        if self.closing:
            return
        self.closing = True
        if self.active:
            with suppress(Exception):
                self.call('close_all', '', check_limit=False)
        for body in list(self.active):
            body.close()


def download_manifest(driver, source, kind, quality, scratch):
    """Finish before Chromium closes; yt-dlp retains format and fragment logic."""
    transport = BrowserTransport(driver)

    class PlayerRH(RequestHandler):
        _SUPPORTED_URL_SCHEMES = ('http', 'https')

        def _check_extensions(self, extensions):
            super()._check_extensions(extensions)
            for key in ('cookiejar', 'timeout', 'legacy_ssl', 'keep_header_casing'):
                extensions.pop(key, None)

        def _send(self, request):
            return transport.send(request)

    class PlayerYoutubeDL(PublicYoutubeDL):
        def build_request_director(self, handlers, preferences=None):
            return YoutubeDL.build_request_director(self, [PlayerRH], preferences=[])

    directory = scratch / 'browser-download'
    directory.mkdir()
    plugin_dirs.value = []
    emit('download', 'Downloading the manifest and media through the existing anonymous Chromium player session; limit=1800s/2 GB.')
    driver.script("document.querySelectorAll('video').forEach(video=>video.pause())")
    try:
        _, paths = fetch(source, kind, quality, directory, ydl_type=PlayerYoutubeDL)
        emit('download', f'Browser media transfer completed; requests={transport.requests}; bytes={transport.received}.')
        return paths
    except (DownloadError, RequestError, ValueError) as exc:
        raise ValueError('Browser media transfer failed: ' + str(exc).removeprefix('ERROR: ')) from None
    finally:
        transport.close()
