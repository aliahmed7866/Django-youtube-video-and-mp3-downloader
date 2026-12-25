"""Use a live anonymous player's Fetch transport for its HLS/DASH download."""
import base64
import io
import re
import shutil
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from requests import RequestException
from yt_dlp import YoutubeDL
from yt_dlp.globals import plugin_dirs
from yt_dlp.networking import Request, RequestHandler, Response
from yt_dlp.networking.exceptions import HTTPError, RequestError, TransportError, UnsupportedRequest
from yt_dlp.utils import DownloadError

from .diagnostics import emit
from .links import public_page
from .public_download import MAX_BYTES, PublicYoutubeDL, fetch

SCRIPT = Path(__file__).with_name('browser_fetch.js').read_text()
READ_ALL_LIMIT = 8 * 1024**2
CHUNK_BYTES = 256 * 1024


class InvalidManifestError(ValueError):
    """A discovered URL returned non-manifest data; another candidate may work."""


def manifest_kind(body):
    # A URL or advertised MIME type is only a hint. Do not attempt to decrypt,
    # unwrap JSON or execute a player's response transformation.
    if body.split(b'\n', 1)[0].rstrip(b'\r') == b'#EXTM3U':
        return 'hls'
    if body.lstrip().startswith((b'<', b'\xef\xbb\xbf<')):
        try:
            if ET.fromstring(body).tag in ('MPD', '{urn:mpeg:dash:schema:mpd:2011}MPD'):
                return 'dash'
        except ET.ParseError:
            pass
    return None


def response_kind(body):
    prefix = body.lstrip()[:1024].lower()
    if not prefix:
        return 'empty'
    if prefix.startswith((b'<!doctype html', b'<html')) or b'<html' in prefix:
        return 'html'
    if prefix.startswith((b'{', b'[')):
        return 'json'
    if prefix.startswith(b'<'):
        return 'xml'
    return 'binary' if b'\0' in prefix else 'text'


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
        target = READ_ALL_LIMIT + 1 if whole else min(size, CHUNK_BYTES)
        while not self.eof and len(self.buffer) < target:
            reply = self.transport.call('read', self.ident, {'maxBytes': CHUNK_BYTES})
            if len(reply['data']) > 4 * ((CHUNK_BYTES + 2) // 3):
                raise TransportError('Browser returned an oversized media chunk.')
            chunk = base64.b64decode(reply['data'], validate=True)
            if len(chunk) > CHUNK_BYTES:
                raise TransportError('Browser returned an oversized media chunk.')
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
        self.manifest_cache = {}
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
        if time.monotonic() > self.deadline:
            raise TransportError('Browser media transfer exceeded its 1800s limit.')
        cached = self.manifest_cache.get(url)
        if cached and not any(k.lower() == 'range' for k in request.headers):
            body, final_url, headers = cached
            return Response(io.BytesIO(body if request.method == 'GET' else b''), final_url,
                            headers, status=200)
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

    def validate_manifest(self, source):
        """Read once in the live frame; let yt-dlp reuse those exact bytes."""
        self.manifest_cache.clear()
        response = self.send(Request(source))
        try:
            body = response.read()
            kind = manifest_kind(body)
            content_type = response.headers.get('Content-Type', '').split(';', 1)[0].lower()
            safe_type = content_type if re.fullmatch(r'[a-z0-9.+/-]{1,100}', content_type) else 'unknown'
            detected = kind or response_kind(body)
            emit('download', f'Browser manifest check: host={urlsplit(response.url).hostname}; '
                 f'HTTP {response.status}; type={safe_type}; bytes={len(body)}; content={detected}.')
            if not kind:
                text = body[:64 * 1024].lower()
                if any(marker in text for marker in (b'cf-chl-', b'challenge-platform', b'verify you are human',
                                                      b'checking your browser', b'complete the captcha')):
                    raise ValueError('The media server is showing a browser verification or CAPTCHA page.')
                if re.search(rb'(?:sign in|log in|subscribe|purchase) to (?:watch|view|play)\b', text):
                    raise ValueError('The media server requires login, payment or permission.')
                raise InvalidManifestError(f'Invalid browser manifest: the selected URL returned {detected}, '
                                           'not an HLS or DASH playlist.')
            headers = {k:v for k,v in response.headers.items() if k.lower() not in ('content-type', 'content-length')}
            headers['Content-Type'] = 'application/vnd.apple.mpegurl' if kind == 'hls' else 'application/dash+xml'
            cached = (body, response.url, headers)
            self.manifest_cache[source] = self.manifest_cache[response.url] = cached
            return kind
        finally:
            response.close()

    def close_responses(self):
        for body in list(self.active):
            body.close()
        self.manifest_cache.clear()

    def close(self):
        if self.closing:
            return
        self.closing = True
        if self.active:
            with suppress(Exception):
                self.call('close_all', '', check_limit=False)
        for body in list(self.active):
            body.close()
        self.manifest_cache.clear()


def player_youtube_dl(transport):
    """A downloader whose requests all use the selected live player frame."""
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

    return PlayerYoutubeDL


def download_player_subtitles(driver, candidates, scratch, transport=None, subtitle_report=None):
    """Collect sidecars for direct/blob media before its browser session closes."""
    from .subtitles import download_subtitles
    if not candidates:
        return []
    owned = transport is None
    report = subtitle_report if subtitle_report is not None else {}
    directory = deadline = None
    tracks = []
    plugin_dirs.value = []
    try:
        transport = transport or BrowserTransport(driver)
        deadline = transport.deadline
        transport.deadline = min(deadline, time.monotonic() + 45)
        directory = Path(tempfile.mkdtemp(prefix='browser-subtitles-', dir=scratch))
        driver.script("document.querySelectorAll('video').forEach(video=>video.pause())")
        with player_youtube_dl(transport)({'quiet': True, 'no_warnings': True, 'socket_timeout': 15,
                                          'proxy': '', 'cachedir': False}) as ydl:
            tracks = download_subtitles(ydl, {}, directory, extra_candidates=candidates, subtitle_report=report)
    except Exception as exc:
        # Caption failures must never discard an otherwise usable episode.
        # Do not include exception text: it can contain signed track URLs.
        report['seen'] = max(report.get('seen', 0), len(candidates))
        report['failed'] = max(report.get('failed', 0), 1)
        emit('subtitles', f'Browser subtitles unavailable ({type(exc).__name__}); continuing without additional captions.')
    finally:
        if directory and not tracks:
            shutil.rmtree(directory, ignore_errors=True)
        if transport is not None:
            if deadline is not None:
                transport.deadline = deadline
            if owned:
                transport.close()
            else:
                transport.close_responses()
    return tracks


def download_manifest(driver, source, kind, quality, scratch, transport=None,
                      subtitle_tracks=None, subtitle_candidates=None, subtitle_report=None):
    """Finish before Chromium closes; yt-dlp retains format and fragment logic."""
    owned = transport is None
    transport = transport or BrowserTransport(driver)
    directory = None
    completed = False
    plugin_dirs.value = []
    emit('download', 'Downloading the manifest and media through the existing anonymous Chromium player session; limit=1800s/2 GB.')
    try:
        driver.script("document.querySelectorAll('video').forEach(video=>video.pause())")
        transport.validate_manifest(source)
        directory = Path(tempfile.mkdtemp(prefix='browser-download-', dir=scratch))
        options = {'ydl_type': player_youtube_dl(transport)}
        if subtitle_tracks is not None:
            options['subtitle_tracks'] = subtitle_tracks
        if subtitle_candidates is not None:
            options['subtitle_candidates'] = subtitle_candidates
        if subtitle_report is not None:
            options['subtitle_report'] = subtitle_report
        _, paths = fetch(source, kind, quality, directory, **options)
        emit('download', f'Browser media transfer completed; requests={transport.requests}; bytes={transport.received}.')
        completed = True
        return paths
    except InvalidManifestError:
        raise
    except (DownloadError, RequestError, ValueError) as exc:
        if 'no m3u header' in str(exc).lower():
            raise InvalidManifestError('Invalid browser manifest: a selected stream playlist did not contain an HLS header.') from None
        raise ValueError('Browser media transfer failed: ' + str(exc).removeprefix('ERROR: ')) from None
    finally:
        if directory and not completed:
            shutil.rmtree(directory, ignore_errors=True)
        if owned:
            transport.close()
        else:
            transport.close_responses()
