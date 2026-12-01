"""Keep the social downloader's options, then save optional subtitle tracks."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from yt_dlp import YoutubeDL, parse_options
from yt_dlp.globals import plugin_dirs
from yt_dlp.postprocessor import PostProcessor
from yt_dlp.utils import DownloadError

from .diagnostics import emit
from .public_download import PublicYoutubeDL, check_connect, probe, save_media
from .subtitles import download_subtitles, normalize_subtitle_info, subtitle_result


class SocialYoutubeDL(YoutubeDL):
    def process_video_result(self, info_dict, download=True):
        # yt-dlp normalizes caption variants even when subtitle writing is off.
        # A malformed optional track must not prevent the main video download.
        normalize_subtitle_info(info_dict)
        return super().process_video_result(info_dict, download)


def finish_subtitles(path, info, quality, session):
    """An optional subtitle failure leaves the completed original media intact."""
    report = {}
    original_streams = probe(path)
    try:
        with tempfile.TemporaryDirectory(prefix='subtitles-', dir=path.parent) as tmp:
            scratch = Path(tmp)
            # Use the requests-only, public-network transport for optional resources.
            # The session is the downloader's anonymous session, not a browser profile.
            opts = {'quiet': True, 'cachedir': False, 'proxy': '', 'socket_timeout': 10,
                    'http_headers': session.params.get('http_headers') or {}}
            with PublicYoutubeDL(opts) as captions:
                captions.cookiejar = session.cookiejar
                tracks = download_subtitles(captions, info, scratch, subtitle_report=report)
            if not tracks and not any(s.get('codec_type') == 'subtitle' for s in original_streams):
                return subtitle_result(original_streams, report)
            print('PROCESSING:', flush=True)
            emit('convert', 'Adding subtitle tracks to the saved video.')
            staged = scratch / 'finished.mp4'
            metadata = save_media([path], 'video', quality, staged,
                                  subtitle_tracks=tracks, subtitle_report=report)
            staged.replace(path)
            return metadata
    except Exception:
        # Optional captions are isolated from the successfully probed media.
        # Do not print exception strings containing signed subtitle URLs.
        report['failed'] = report.get('failed', 0) + 1
        emit('subtitles', 'Subtitles could not be saved; the completed original video was kept.')
        return subtitle_result(original_streams, report)


class SubtitleFinishPP(PostProcessor):
    def __init__(self, downloader, quality, guard_state):
        super().__init__(downloader)
        self.quality = quality
        self.guard_state = guard_state

    def run(self, info):
        path = Path(info['filepath']).resolve()
        self.guard_state['subtitles'] = True
        try:
            metadata = finish_subtitles(path, info, self.quality, self._downloader)
        finally:
            self.guard_state['subtitles'] = False
        print('RESULT:' + json.dumps({'title': info.get('title') or path.stem,
                                     'filepath': str(path), **metadata}), flush=True)
        return [], info


def main(quality, args):
    if quality not in {'360', '480', '720', '1080', '1440', '2160'}:
        raise ValueError('Choose a supported video quality.')
    options = parse_options(args)
    # after_move forceprint runs before its postprocessors. Emit our own small
    # RESULT only after inspecting the final file, never extractor metadata.
    options.ydl_opts.get('forceprint', {}).pop('after_move', None)
    options.ydl_opts['writesubtitles'] = False
    options.ydl_opts['writeautomaticsub'] = False
    plugin_dirs.value = []
    state = {'subtitles': False}

    def guard(event, values):
        if state['subtitles'] and event == 'socket.connect':
            check_connect(values[1])

    sys.addaudithook(guard)
    with SocialYoutubeDL(options.ydl_opts) as ydl:
        ydl.add_post_processor(SubtitleFinishPP(ydl, quality, state), when='after_move')
        return ydl.download(options.urls)


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except (ValueError, OSError, DownloadError, subprocess.SubprocessError) as exc:
        sys.exit(f'ERROR: {exc}')
