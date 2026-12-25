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
from .transfer_policy import FRAGMENT_WORKERS
from .subtitles import (MAX_TRACKS, TEXT_CODECS, TEXT_FORMATS, add_issue, clean_label,
                        download_subtitles, language_code, mp4_language, subtitle_result, track_priority)
from .subtitles import normalize_subtitle_info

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

    def process_video_result(self, info_dict, download=True):
        normalize_subtitle_info(info_dict)
        return super().process_video_result(info_dict, download)


def check_connect(address):
    try:
        allowed = isinstance(address, tuple) and public_ip(address[0])
    except ValueError:
        allowed = False
    if not allowed:
        raise PermissionError('Only public Internet destinations can be downloaded.')


def fetch(url, kind, quality, scratch, referer=None, cookies=None, user_agent=None, ydl_type=None,
          subtitle_tracks=None, subtitle_candidates=None, subtitle_report=None):
    last_update = 0
    heartbeat = 0

    def progress(event):
        nonlocal last_update, heartbeat
        received = event.get('downloaded_bytes') or 0
        if time.monotonic() - heartbeat >= 10:
            emit('download', f'Media transfer active; received={received} bytes.')
            heartbeat = time.monotonic()
        if received > MAX_BYTES:
            raise ValueError('The source exceeds the 2 GB download limit.')
        now = time.monotonic()
        if now - last_update >= .5 or event.get('status') == 'finished':
            total = event.get('total_bytes') or event.get('total_bytes_estimate')
            percent = min(99, int(received * 100 / total)) if total else ''
            print(f'PROGRESS:{percent}|{event.get("speed") or 0}', flush=True)
            last_update = now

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
        # The live player owns one WebDriver command channel. Use parallel
        # fragments only with native HTTP, never share that browser session.
        'concurrent_fragment_downloads': 1 if ydl_type else FRAGMENT_WORKERS,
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
        if kind == 'video' and subtitle_tracks is not None:
            subtitle_tracks.extend(download_subtitles(ydl, info, scratch, subtitle_candidates, subtitle_report))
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


def save_media(paths, kind, quality, output, subtitle_tracks=None, subtitle_report=None):
    report = subtitle_report if subtitle_report is not None else {}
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
    selected = []
    if kind == 'video':
        embedded = [(key, stream) for key, stream in streams if stream.get('codec_type') == 'subtitle']
        add_issue(report, 'seen', len(embedded))
        for key, stream in embedded:
            if stream.get('codec_name') in TEXT_CODECS:
                selected.append({'map': key, 'language': language_code(stream.get('tags', {}).get('language')),
                                 'label': clean_label(stream.get('tags', {}).get('title') or stream.get('tags', {}).get('handler_name')),
                                 'default': bool(stream.get('disposition', {}).get('default'))})
            else:
                add_issue(report, 'unsupported')
                emit('subtitles', 'An embedded subtitle track cannot be converted to MP4 text subtitles; video and audio will be preserved.')
        for track in subtitle_tracks or []:
            if not isinstance(track, dict) or not isinstance(track.get('path'), (str, Path)):
                add_issue(report, 'failed')
                emit('subtitles', 'A subtitle file record was invalid; continuing with the video.')
                continue
            path = Path(track['path'])
            demuxer = TEXT_FORMATS.get(path.suffix.lower().lstrip('.'))
            if demuxer is None or not path.is_file():
                add_issue(report, 'failed')
                emit('subtitles', 'A downloaded subtitle file is unavailable or unsupported; continuing with the video.')
                continue
            # A dedicated text demuxer cannot interpret playlist/network inputs.
            try:
                check = subprocess.run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-f', demuxer,
                                        '-show_streams', '-of', 'json', str(path)],
                                       capture_output=True, text=True, timeout=15)
                parsed = json.loads(check.stdout).get('streams', []) if check.returncode == 0 else []
            except (ValueError, OSError, subprocess.TimeoutExpired):
                parsed = []
            if not any(s.get('codec_type') == 'subtitle' and s.get('codec_name') in TEXT_CODECS for s in parsed):
                add_issue(report, 'failed')
                emit('subtitles', 'A downloaded subtitle could not be parsed; continuing with the video.')
                continue
            selected.append({**track, 'demuxer': demuxer})
        selected.sort(key=track_priority)
        if len(selected) > MAX_TRACKS:
            add_issue(report, 'omitted', len(selected)-MAX_TRACKS)
            selected = selected[:MAX_TRACKS]
            emit('subtitles', f'Keeping {MAX_TRACKS} subtitle tracks in the final MP4.')
    if selected:
        # Keep input options before output options. Existing audio/video mapping
        # is retained exactly, and external subtitle files receive separate inputs.
        input_end = 5 + sum(len(MEDIA_INPUT) + 2 for _ in paths)
        additions, maps = [], []
        next_input = len(paths)
        for index, track in enumerate(selected):
            key = track.get('map')
            if key is None:
                additions += ['-protocol_whitelist', 'file', '-f', track['demuxer'], '-i', str(track['path'])]
                key = f'{next_input}:s:0'
                next_input += 1
            language = mp4_language(track.get('language'))
            label = clean_label(track.get('label')) or language
            maps += ['-map', key, f'-metadata:s:s:{index}', f'language={language}',
                     f'-metadata:s:s:{index}', f'title={label}', f'-metadata:s:s:{index}', f'handler_name={label}',
                     f'-disposition:s:{index}', 'default' if index == 0 else '0']
        with_subtitles = [*args[:input_end], *additions, *args[input_end:], *maps, '-c:s', 'mov_text', str(output)]
        attempt = subprocess.run(with_subtitles, capture_output=True, text=True)
        if attempt.returncode:
            add_issue(report, 'failed', len(selected))
            emit('subtitles', 'Subtitle conversion failed; saving the video and audio without the failed subtitle tracks.')
            Path(output).unlink(missing_ok=True)
            subprocess.run([*args, str(output)], check=True)
    else:
        subprocess.run([*args, str(output)], check=True)
    result = subtitle_result(probe(output), report)
    emit('subtitles', f'Subtitle result: {result["subtitle_status"]}; saved tracks={result["subtitle_count"]}.')
    return result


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
    subtitle_tracks, subtitle_report = [], {}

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
                title, paths = fetch(url, kind, quality, extracted, None, None, None, None,
                                     subtitle_tracks, None, subtitle_report)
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
            subtitle_tracks.clear()
            subtitle_report.clear()
            fetching = False
            result = browser_result(public_page(url), scratch, kind, quality)
            fetching = True
            browser_subtitle_report = result.get('subtitle_report')
            browser_subtitle_report = browser_subtitle_report if isinstance(browser_subtitle_report, dict) else {}
            for counter in ('seen', 'failed', 'unsupported', 'omitted'):
                value = browser_subtitle_report.get(counter, 0)
                if isinstance(value, int) and 0 <= value <= 10000:
                    subtitle_report[counter] = value
            browser_subtitles = result.get('subtitles')
            for track in (browser_subtitles if isinstance(browser_subtitles, list) else [])[:MAX_TRACKS]:
                try:
                    path = (scratch / track['path']).resolve()
                    if not path.is_relative_to(scratch.resolve()) or not path.is_file():
                        raise ValueError()
                    subtitle_tracks.append({**track, 'path': str(path)})
                except (KeyError, TypeError, ValueError, OSError):
                    add_issue(subtitle_report, 'failed')
                    emit('subtitles', 'Browser returned an invalid subtitle file; continuing with the video.')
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
                                     scratch / 'browser-cookies.txt', result.get('user_agent'), None,
                                     subtitle_tracks, None, subtitle_report)
                title = result['title'] or title
            print('TITLE:' + json.dumps(title), flush=True)
        fetching = False
        print('PROCESSING:', flush=True)
        emit('convert', 'Checking media and converting to the selected format.')
        ext = 'mp3' if kind == 'audio' else 'mp4'
        staged = scratch / f'finished.{ext}'
        if subtitle_tracks or any(subtitle_report.values()):
            subtitle_metadata = save_media(paths, kind, quality, staged, subtitle_tracks, subtitle_report)
        else:
            subtitle_metadata = save_media(paths, kind, quality, staged)
        stem = sanitize_filename(title).strip('. ').encode()[:140].decode(errors='ignore') or 'Video'
        output = Path(directory) / f'{stem}.{ext}'
        staged.replace(output)
        print('RESULT:' + json.dumps({'title': title, 'filepath': str(output),
                                     **(subtitle_metadata or subtitle_result([], subtitle_report))}), flush=True)


def cli():
    try:
        main(*sys.argv[1:])
    except subprocess.TimeoutExpired:
        sys.exit("ERROR: Browser playback timed out.")
    except (ValueError, OSError, DownloadError, HTTPError, subprocess.CalledProcessError) as exc:
        sys.exit(f'ERROR: {exc}')


if __name__ == '__main__':
    cli()
