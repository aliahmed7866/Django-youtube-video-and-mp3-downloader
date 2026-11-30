"""Download one video from a public web page in an isolated worker process."""
import json
import re
import subprocess
import sys
import time
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from yt_dlp import YoutubeDL
from yt_dlp.extractor.generic import GenericIE
from yt_dlp.globals import plugin_dirs
from yt_dlp.networking.exceptions import HTTPError
from yt_dlp.utils import DownloadError, ExtractorError, RegexNotFoundError, UnsupportedError, sanitize_filename, smuggle_url

from .links import public_ip, public_page
from .diagnostics import emit

MAX_BYTES = 2 * 1024**3
# Local postprocessing accepts media containers, never playlist or concat instructions.
MEDIA_INPUT = ['-protocol_whitelist', 'file', '-format_whitelist',
               'mov,matroska,webm,mpegts,mpeg,mpegvideo,flv,avi,asf,ogg,aac,mp3,flac,wav,ac3,eac3']


class MediaTransferError(ValueError):
    """An HTTP rejection after extraction succeeded, not an inaccessible page."""
    def __init__(self, status):
        self.status = status
        super().__init__(f'Media request rejected (HTTP {status}).')


class PlayerFrame(HTMLParser):
    """Find a publisher-labelled player iframe that yt-dlp did not recognise."""
    src = None

    def handle_starttag(self, tag, attrs):
        if tag != 'iframe' or self.src:
            return
        attrs = dict(attrs)
        src = attrs.get('src') or attrs.get('data-src')
        if src:
            hint = ' '.join(filter(None, (src, attrs.get('title'), attrs.get('class'), attrs.get('id'))))
            if re.search(r'(?:^|[\W_])(video|player|embed)(?:[\W_]|$)', hint, re.I):
                self.src = src


class PageExtractor(GenericIE):
    followed_player = False

    @classmethod
    def ie_key(cls):
        return 'Generic'

    def _extract_embeds(self, url, webpage, **kwargs):
        entries = list(super()._extract_embeds(url, webpage, **kwargs))
        if entries or self.followed_player:
            return entries
        player = PlayerFrame()
        player.feed(webpage)
        if player.src:
            base = kwargs['urlh'].url
            try:
                frame = public_page(urljoin(base, player.src))
            except ValueError:
                return []
            if frame != base:
                self.followed_player = True
                return [self.url_result(smuggle_url(frame, {'referer': base}))]
        return []


class PublicYoutubeDL(YoutubeDL):
    def build_request_director(self, handlers, preferences=None):
        # Requests supports HTTP(S) and connects using Python sockets (including redirects).
        return super().build_request_director([h for h in handlers if h.RH_NAME == 'requests'])

    def process_ie_result(self, ie_result, download=True, extra_info=None):
        if ie_result.get('availability') in ('private', 'premium_only', 'subscriber_only', 'needs_auth'):
            raise ValueError('This video requires login or a subscription.')
        if ie_result.get('is_live') or ie_result.get('live_status') in ('is_live', 'is_upcoming'):
            raise ValueError('Live video is not supported.')
        return super().process_ie_result(ie_result, download, extra_info)


def check_connect(address):
    try:
        allowed = isinstance(address, tuple) and public_ip(address[0])
    except ValueError:
        allowed = False
    if not allowed:
        raise PermissionError('Only public Internet destinations can be downloaded.')


def fetch(url, kind, quality, scratch, referer=None, cookies=None, user_agent=None, ydl_type=None):
    last_percent = None
    heartbeat = 0

    def progress(event):
        nonlocal last_percent, heartbeat
        received = event.get('downloaded_bytes') or 0
        if time.monotonic() - heartbeat >= 10:
            emit('download', f'Media transfer active; received={received} bytes.')
            heartbeat = time.monotonic()
        if received > MAX_BYTES:
            raise ValueError('The source exceeds the 2 GB download limit.')
        total = event.get('total_bytes') or event.get('total_bytes_estimate')
        if total:
            percent = min(99, int(received * 100 / total))
            if percent != last_percent:
                print(f'PROGRESS:{percent}%', flush=True)
                last_percent = percent

    # Use a known-size rendition first. A single unlabelled or larger source can
    # still be saved at the requested resolution during local conversion.
    if kind == 'video':
        capped = [fmt for dim in ('height', 'width')
                  for fmt in (f'bv[{dim}<={quality}]+ba', f'b[{dim}<={quality}]')]
        selector = '/'.join([*capped, 'bv+ba', 'b', 'bv'])
    else:
        selector = 'ba/b'
    opts = {
        'format': selector, 'noplaylist': True, 'playlist_items': '1', 'lazy_playlist': True,
        'proxy': '', 'cachedir': False, 'js_runtimes': {}, 'quiet': True, 'noprogress': True, 'check_formats': False,
        'socket_timeout': 20, 'retries': 3, 'fragment_retries': 3,
        'external_downloader': {'default': 'native'}, 'skip_unavailable_fragments': False,
        'max_filesize': MAX_BYTES, 'progress_hooks': [progress],
        'ffmpeg_location': str(scratch),  # No external tools in the fetch phase.
    }
    if cookies:
        opts['cookiefile'] = str(cookies)
    if referer:
        opts['http_headers'] = {'Referer': public_page(referer)}
    if user_agent:
        opts.setdefault('http_headers', {})['User-Agent'] = user_agent
    with (ydl_type or PublicYoutubeDL)(opts) as ydl:
        emit('extract', f'Reading {url}; request timeout=20s; retries=3.')
        ydl.add_info_extractor(PageExtractor())
        info = ydl.extract_info(url, download=False)
        while info and info.get('_type') in ('multi_video', 'playlist'):
            info = next(iter(info.get('entries') or ()), None)
        if not info:
            raise ValueError('No downloadable video was found on this page.')
        if info.get('is_live') or info.get('live_status') in ('is_live', 'is_upcoming'):
            raise ValueError('Live video is not supported.')
        title = info.get('title') or 'Video'
        print('TITLE:' + json.dumps(title), flush=True)
        paths = []
        for index, fmt in enumerate(info.get('requested_formats') or [info]):
            emit('download', f'Downloading media track {index + 1}; transport={fmt.get("protocol", "unknown")}.')
            if fmt.get('protocol') not in ('http', 'https', 'm3u8', 'm3u8_native', 'http_dash_segments'):
                raise ValueError('Unsupported media transport. Try a direct video link.')
            if fmt.get('has_drm') is True:
                raise ValueError('This video uses DRM.')
            path = scratch / f'source-{index}'
            stream = {**info, **fmt}
            stream.pop('requested_formats', None)
            try:
                success, _ = ydl.dl(str(path), stream)
            except (HTTPError, DownloadError) as exc:
                cause = exc.exc_info[1] if isinstance(exc, DownloadError) and exc.exc_info else exc
                if isinstance(cause, HTTPError):
                    raise MediaTransferError(cause.status) from None
                raise
            if not success or not path.is_file():
                raise ValueError('The source download was incomplete or exceeded the 2 GB limit.')
            paths.append(path)
    return title, paths


def probe(path):
    result = subprocess.run(['ffprobe', '-v', 'error', *MEDIA_INPUT, '-show_streams',
                             '-of', 'json', str(path)], capture_output=True, text=True)
    if result.returncode:
        raise ValueError('Unsupported media. The page did not return a playable media file.')
    return json.loads(result.stdout)['streams']


def save_media(paths, kind, quality, output):
    streams = [(f'{index}:{s["index"]}', s) for index, path in enumerate(paths) for s in probe(path)]
    audio = next(((key, s) for key, s in streams if s.get('codec_type') == 'audio'), None)
    args = ['ffmpeg', '-nostdin', '-v', 'error', '-y']
    for path in paths:
        args += [*MEDIA_INPUT, '-i', str(path)]
    if kind == 'audio':
        if not audio:
            raise ValueError('This clip has no audio track. Choose Video to save it.')
        args += ['-map', audio[0], '-c:a', 'libmp3lame', '-b:a', f'{quality}k']
    else:
        video = next(((key, s) for key, s in streams if s.get('codec_type') == 'video'
                      and not s.get('disposition', {}).get('attached_pic')), None)
        if not video:
            raise ValueError('No video track was found on this page.')
        key, track = video
        args += ['-map', key]
        resize = min(track['width'], track['height']) > int(quality)
        if track['codec_name'] == 'h264' and track.get('pix_fmt') == 'yuv420p' and not resize:
            args += ['-c:v', 'copy']
        else:
            # Keep the source aspect ratio and never upscale a small source.
            short_edge = f'trunc(min(min(iw,ih),{quality})/2)*2'
            scale = f"scale='if(gte(iw,ih),-2,{short_edge})':'if(gte(iw,ih),{short_edge},-2)'"
            args += ['-vf', scale, '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p']
        if audio:
            args += ['-map', audio[0], '-c:a', 'copy' if audio[1]['codec_name'] == 'aac' else 'aac']
        args += ['-movflags', '+faststart']
    subprocess.run([*args, str(output)], check=True)


def browser_result(url, scratch, kind='video', quality='720'):
    print('BROWSING:', flush=True)
    emit('browser_start', 'Starting isolated browser discovery; discovery/recording limit=410s; browser media transfer limit=1800s.')
    with subprocess.Popen([sys.executable, '-m', 'mediahub.browser_probe', url, str(scratch), kind, quality],
                          stdout=subprocess.PIPE, text=True) as process:
        try:
            output, _ = process.communicate(timeout=2210)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            emit('browser_start', 'Browser subprocess exceeded its 2210s total limit and was stopped.')
            raise
        result = json.loads(output) if output.strip() else {}
        if process.returncode or not result:
            raise ValueError(result.get('error', 'Browser playback could not start.'))
        return result


def main(kind, quality, directory, url, mode='extract'):
    fetching = True

    def guard(event, args):
        if event == 'socket.connect':
            check_connect(args[1])
        elif event == 'subprocess.Popen' and fetching:
            # Only native downloads are allowed. External processes would open
            # connections outside the Python socket checks.
            raise PermissionError('This player requires unsupported external extraction.')

    sys.addaudithook(guard)
    plugin_dirs.value = []
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        scratch = Path(tmp)
        if mode == 'extract':
            extracted = scratch / 'extracted'
            extracted.mkdir()
            try:
                title, paths = fetch(url, kind, quality, extracted)
            except MediaTransferError as exc:
                if exc.status != 403:
                    raise
                emit('browser_start', 'Extracted media request rejected (HTTP 403). '
                     'Trying the original page once in a fresh anonymous browser session.')
                mode = 'browser'
            except DownloadError as exc:
                cause = exc.exc_info[1] if exc.exc_info else None
                no_formats = isinstance(cause, ExtractorError) and cause.cause is None and re.fullmatch(
                    r'No (?:video )?formats found[.!]?', cause.orig_msg, re.I)
                blogger_layout = isinstance(cause, RegexNotFoundError) and cause.ie == 'blogger.com'
                if not isinstance(cause, UnsupportedError) and not no_formats and not blogger_layout:
                    raise
                if blogger_layout:
                    emit('browser_start', 'Blogger extractor could not read the current player layout. Trying the original page in an anonymous browser.')
                mode = 'browser'
        if mode == 'browser':
            fetching = False
            result = browser_result(public_page(url), scratch, kind, quality)
            fetching = True
            if result['source'] == 'files':
                title = result['title'] or 'Video'
                paths = [(scratch / name).resolve() for name in result['paths']]
                if not paths or any(not p.is_relative_to(scratch.resolve()) or not p.is_file() for p in paths):
                    raise ValueError('Browser download returned an invalid media file.')
            elif result['source'] == 'blob':
                title, paths = result['title'] or 'Video', [scratch / 'browser-media']
            else:
                candidate = public_page(result['source'])
                # Never resume files from the rejected source with a different URL.
                browser_download = scratch / 'browser-download'
                browser_download.mkdir()
                title, paths = fetch(candidate, kind, quality, browser_download, result['referer'],
                                     scratch / 'browser-cookies.txt', result.get('user_agent'))
                title = result['title'] or title
            print('TITLE:' + json.dumps(title), flush=True)
        fetching = False
        print('PROCESSING:', flush=True)
        emit('convert', 'Checking media and converting to the selected format.')
        ext = 'mp3' if kind == 'audio' else 'mp4'
        staged = scratch / f'finished.{ext}'
        save_media(paths, kind, quality, staged)
        stem = sanitize_filename(title).strip('. ').encode()[:140].decode(errors='ignore') or 'Video'
        output = Path(directory) / f'{stem}.{ext}'
        staged.replace(output)
        print('RESULT:' + json.dumps({'title': title, 'filepath': str(output)}), flush=True)


def cli():
    try:
        main(*sys.argv[1:])
    except subprocess.TimeoutExpired:
        sys.exit("ERROR: Browser playback timed out.")
    except (ValueError, OSError, DownloadError, HTTPError, subprocess.CalledProcessError) as exc:
        sys.exit(f'ERROR: {exc}')


if __name__ == '__main__':
    cli()
