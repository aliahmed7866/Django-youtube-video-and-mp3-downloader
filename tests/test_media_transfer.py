import io
import subprocess
import sys

import pytest
from yt_dlp.networking.common import Response
from yt_dlp.networking.exceptions import HTTPError
from yt_dlp.utils import DownloadError

from mediahub import public_download
from mediahub.worker import friendly_error


@pytest.mark.parametrize('wrapped', [False, True])
def test_media_http_error_keeps_transfer_context(tmp_path, monkeypatch, wrapped):
    error = HTTPError(Response(io.BytesIO(), 'https://media.example.org/stream', {}, status=403))
    if wrapped:
        error = DownloadError('transfer failed', exc_info=(type(error), error, None))

    class Downloader:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def add_info_extractor(self, extractor):
            pass

        def extract_info(self, *args, **kwargs):
            return {'title': 'Demo', 'protocol': 'https'}

        def dl(self, *args):
            raise error

    monkeypatch.setattr(public_download, 'PublicYoutubeDL', Downloader)
    with pytest.raises(public_download.MediaTransferError) as caught:
        public_download.fetch('https://media.example.org/watch', 'video', '720', tmp_path)
    assert caught.value.status == 403
    assert 'media server refused' in friendly_error(str(caught.value))


@pytest.mark.parametrize('browser_fails', [False, True])
def test_retry_isolates_partial_tracks_and_cleans_up(tmp_path, browser_fails):
    # A failed second track must never leave the first track available for reuse
    # by the browser's different source. Run separately because main installs an
    # audit hook that intentionally lasts for the downloader process's lifetime.
    script = '''
import sys
from pathlib import Path
from mediahub import public_download as dl
browser_fails = sys.argv[2] == 'True'
attempts = []
browser_calls = []
def fetch(url, kind, quality, scratch, *args):
    attempts.append(url)
    assert not (scratch / 'source-0').exists(), 'reused completed track from rejected source'
    assert not (scratch / 'source-1.part').exists(), 'reused partial track from rejected source'
    if len(attempts) == 1:
        (scratch / 'source-0').write_bytes(b'old video')
        (scratch / 'source-1.part').write_bytes(b'partial audio')
        raise dl.MediaTransferError(403)
    if browser_fails:
        raise dl.MediaTransferError(403)
    path = scratch / 'source-0'
    path.write_bytes(b'fresh media')
    return 'Fresh', [path]
def browse(url, scratch, kind, quality):
    assert (kind, quality) == ('video', '720')
    browser_calls.append(url)
    return {'source':'https://media.example.org/fresh', 'referer':url, 'title':'Fresh'}
def save(paths, kind, quality, output):
    assert [path.read_bytes() for path in paths] == [b'fresh media']
    output.write_bytes(b'converted fresh media')
dl.fetch, dl.browser_result, dl.save_media = fetch, browse, save
try:
    dl.main('video', '720', sys.argv[1], 'https://media.example.org/watch')
except dl.MediaTransferError:
    assert browser_fails
else:
    assert not browser_fails
assert attempts == ['https://media.example.org/watch', 'https://media.example.org/fresh']
assert browser_calls == ['https://media.example.org/watch']
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(browser_fails)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert not list(tmp_path.glob('tmp*'))
    assert sorted(p.name for p in tmp_path.iterdir()) == ([] if browser_fails else ['Fresh.mp4'])


def test_403_does_not_claim_a_login_requirement():
    assert 'server refused' in friendly_error('ERROR: HTTP Error 403: Forbidden')
    assert 'requires account' not in friendly_error('ERROR: HTTP Error 403: Forbidden')
    assert 'requires account' in friendly_error('ERROR: This player requires login or a subscription.')


def test_last_error_takes_precedence_over_browser_log_noise():
    log = 'ERROR: Unsupported URL: https://media.example.org/watch\nChromium: drm device unavailable\n'
    assert 'media server refused' in friendly_error(log + 'ERROR: Media request rejected (HTTP 403).')
    assert 'DRM' in friendly_error(log + 'HTTP 403 for advertisement\nERROR: This video uses DRM.')
