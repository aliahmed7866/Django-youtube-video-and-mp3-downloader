"""Exercise the social CLI wrapper with real media and a local test extractor."""
import functools
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import DownloadError

from mediahub import social_download
from mediahub.public_download import probe
from mediahub.worker import command


@pytest.fixture(scope='module')
def subtitle_site(tmp_path_factory):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg and FFprobe are required for subtitle integration')
    root = tmp_path_factory.mktemp('social-subtitle-site')
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=96x64:r=8',
                    '-f', 'lavfi', '-i', 'sine=frequency=330', '-t', '1',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                    str(root / 'clip.mp4')], check=True)
    (root / 'captions.vtt').write_text('WEBVTT\n\n00:00.000 --> 00:00.800\nA test caption.\n')
    (root / 'broken.vtt').write_text('<html><body>Not a subtitle</body></html>')

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(QuietHandler, directory=root))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield root, f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def install_extractor(monkeypatch, base, *, subtitles=None, missing_media=False):
    class FixtureIE(InfoExtractor):
        _VALID_URL = r'https://www\.youtube\.com/watch\?v=(?P<id>[a-z]{11})'

        def _real_extract(self, url):
            return {'id': self._match_id(url), 'title': 'Subtitle fixture',
                    'formats': [{'url': base + ('/missing.mp4' if missing_media else '/clip.mp4'),
                                 'ext': 'mp4', 'format_id': 'test', 'height': 64, 'width': 96,
                                 'vcodec': 'h264', 'acodec': 'aac'}],
                    'subtitles': subtitles if subtitles is not None else
                    {'en': [{'url': base + '/captions.vtt', 'ext': 'vtt'}]}}

    class FixtureYoutubeDL(social_download.SocialYoutubeDL):
        def __init__(self, options):
            super().__init__(options, auto_init=False)
            self.add_info_extractor(FixtureIE())

    monkeypatch.setattr(social_download, 'SocialYoutubeDL', FixtureYoutubeDL)
    # Localhost is allowed only for this controlled HTTP fixture. Production
    # still validates public URLs and the resolved socket destination.
    monkeypatch.setattr('mediahub.subtitles.public_page', lambda url: url)
    connections = []
    monkeypatch.setattr(social_download, 'check_connect', connections.append)
    return connections


def run_wrapper(directory):
    args = command({'url': 'https://www.youtube.com/watch?v=abcdefghijk',
                    'kind': 'video', 'quality': '720', 'mode': 'auto'}, directory)
    assert args[2] == 'mediahub.social_download'
    return social_download.main(args[3], args[4:])


def only_result(capsys):
    output = capsys.readouterr().out
    results = [json.loads(line[7:]) for line in output.splitlines() if line.startswith('RESULT:')]
    assert len(results) == 1, output
    result = results[0]
    assert set(result) == {'title', 'filepath', 'subtitle_status', 'subtitle_languages', 'subtitle_count'}
    return result


def test_social_result_is_emitted_once_after_real_subtitle_mux(subtitle_site, tmp_path, monkeypatch, capsys):
    _, base = subtitle_site
    connections = install_extractor(monkeypatch, base)
    assert run_wrapper(tmp_path) == 0
    result = only_result(capsys)
    assert result['subtitle_status'] == 'included'
    assert result['subtitle_count'] == 1
    assert result['subtitle_languages'] == ['eng']
    streams = probe(Path(result['filepath']))
    captions = [stream for stream in streams if stream['codec_type'] == 'subtitle']
    assert len(captions) == 1
    assert captions[0]['codec_name'] == 'mov_text'
    assert captions[0]['tags']['language'] == 'eng'
    assert {stream['codec_type'] for stream in streams} == {'video', 'audio', 'subtitle'}
    assert connections, 'The wrapper must guard optional subtitle socket connections'


@pytest.mark.parametrize('failure', ['missing_caption', 'invalid_caption', 'malformed_metadata',
                                     'fetch_exception', 'mux_exception'])
def test_optional_social_subtitle_failures_keep_original_video(
        subtitle_site, tmp_path, monkeypatch, capsys, failure):
    root, base = subtitle_site
    subtitles = {'en': [{'url': base + '/captions.vtt', 'ext': 'vtt'}]}
    if failure in ('missing_caption', 'invalid_caption'):
        subtitles['en'][0]['url'] = base + ('/missing.vtt' if failure == 'missing_caption' else '/broken.vtt')
    elif failure == 'malformed_metadata':
        subtitles = {'en': None}
    install_extractor(monkeypatch, base, subtitles=subtitles)
    if failure == 'fetch_exception':
        def fail_fetch(*_args, **_kwargs):
            raise TypeError('Unexpected optional subtitle metadata')
        monkeypatch.setattr(social_download, 'download_subtitles', fail_fetch)
    elif failure == 'mux_exception':
        def fail_mux(_paths, _kind, _quality, output, **_kwargs):
            output.write_bytes(b'incomplete subtitle mux')
            raise ValueError('Optional subtitle could not be muxed')
        monkeypatch.setattr(social_download, 'save_media', fail_mux)
    original_hash = hashlib.sha256((root / 'clip.mp4').read_bytes()).digest()
    assert run_wrapper(tmp_path) == 0
    result = only_result(capsys)
    saved = Path(result['filepath'])
    assert hashlib.sha256(saved.read_bytes()).digest() == original_hash
    assert result['subtitle_status'] == 'unavailable'
    assert result['subtitle_count'] == 0
    assert result['subtitle_languages'] == []
    assert {stream['codec_type'] for stream in probe(saved)} == {'video', 'audio'}
    assert not list(tmp_path.glob('subtitles-*'))


def test_social_media_failure_is_not_reported_as_subtitle_success(
        subtitle_site, tmp_path, monkeypatch, capsys):
    _, base = subtitle_site
    install_extractor(monkeypatch, base, missing_media=True)
    try:
        status = run_wrapper(tmp_path)
    except DownloadError:
        status = 1
    assert status != 0
    output = capsys.readouterr().out
    assert not any(line.startswith('RESULT:') for line in output.splitlines())
    assert not list(tmp_path.glob('*.mp4'))
