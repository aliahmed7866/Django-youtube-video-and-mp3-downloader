import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from yt_dlp.networking.common import Response

from mediahub import public_download, subtitles


VTT = b'WEBVTT\n\n00:00:00.500 --> 00:00:01.750\nHello from subtitles\n'
SRT = b'1\n00:00:00,500 --> 00:00:01,750\nBonjour\n'
ASS = b'''[Script Info]
ScriptType: v4.00+
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.50,0:00:01.75,Default,,0,0,0,,Embedded subtitle
'''


class Downloader:
    def __init__(self, bodies, headers=None, final_url=None):
        self.bodies = bodies
        self.headers = headers or {}
        self.final_url = final_url
        self.requests = []

    def urlopen(self, request):
        self.requests.append(request)
        body = self.bodies[request.url]
        if isinstance(body, Exception):
            raise body
        return Response(io.BytesIO(body), self.final_url or request.url, self.headers)


def test_manual_tracks_prefer_english_and_one_format_per_language(tmp_path):
    en, fr, extra = ['https://example.org/' + path for path in ('en.vtt', 'fr.srt', 'ja.ass')]
    ydl = Downloader({en: VTT, fr: SRT, extra: ASS})
    report = {}
    tracks = subtitles.download_subtitles(ydl, {'subtitles': {
        'fr': [{'url': fr, 'ext': 'srt'}],
        'en': [{'url': 'https://example.org/en.json3', 'ext': 'json3'}, {'url': en, 'ext': 'vtt'}],
    }}, tmp_path, [{'url': extra, 'language': 'ja', 'label': 'Japanese'},
                   {'url': en, 'language': 'en'}], report)
    assert [t['language'] for t in tracks] == ['en', 'fr', 'ja']
    assert [Path(t['path']).read_bytes() for t in tracks] == [VTT, SRT, ASS]
    assert report == {'seen': 3}
    assert ydl.requests[0].url == en
    assert ydl.requests[0].extensions['timeout'] <= 10


def test_optional_failure_reports_no_signed_url_or_body(tmp_path, capsys):
    bad = 'https://example.org/sub.vtt?token=VERY_PRIVATE'
    ydl = Downloader({bad: b'<html>VERY_PRIVATE credential error</html>'})
    report = {}
    assert subtitles.download_subtitles(ydl, {}, tmp_path, [{'url': bad, 'language': 'en'}], report) == []
    assert report == {'seen': 1, 'failed': 1}
    assert subtitles.subtitle_result([], report)['subtitle_status'] == 'unavailable'
    assert 'VERY_PRIVATE' not in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('url', ['http://127.0.0.1/sub.vtt', 'file:///etc/passwd', 'https://user:secret@example.org/a.vtt',
                                 'http://[invalid/sub.vtt'])
def test_private_or_credential_urls_never_requested(tmp_path, url):
    ydl = Downloader({})
    assert subtitles.download_subtitles(ydl, {}, tmp_path, [{'url': url}], {}) == []
    assert not ydl.requests


def test_private_final_url_is_not_saved(tmp_path):
    url = 'https://example.org/sub.vtt'
    ydl = Downloader({url: VTT}, final_url='http://127.0.0.1/secret')
    assert subtitles.download_subtitles(ydl, {}, tmp_path, [{'url': url}], {}) == []
    assert not list(tmp_path.iterdir())


def test_track_and_size_limits_are_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(subtitles, 'MAX_TRACK_BYTES', len(VTT)-1)
    ydl = Downloader({'https://example.org/a.vtt': VTT})
    report = {}
    assert subtitles.download_subtitles(ydl, {}, tmp_path, [{'url': 'https://example.org/a.vtt'}], report) == []
    assert report['failed'] == 1
    monkeypatch.setattr(subtitles, 'MAX_TRACK_BYTES', 4096)
    candidates = [{'url': f'https://example.org/{number}.vtt', 'language': 'en' if number == 9 else 'ja'} for number in range(10)]
    ydl = Downloader({c['url']: VTT for c in candidates})
    report = {}
    tracks = subtitles.download_subtitles(ydl, {}, tmp_path, candidates, report)
    assert len(tracks) == len(ydl.requests) == 8
    assert tracks[0]['language'] == 'en'
    assert report['omitted'] == 2


def test_timeout_and_unsupported_segmented_tracks_do_not_fail_video(tmp_path, monkeypatch):
    times = iter([0, 46])
    monkeypatch.setattr(subtitles.time, 'monotonic', lambda: next(times))
    report = {}
    ydl = Downloader({})
    assert subtitles.download_subtitles(ydl, {}, tmp_path, [
        {'url': 'https://example.org/a.m3u8', 'ext': 'vtt', 'protocol': 'm3u8_native'},
        {'url': 'https://example.org/b.vtt'}], report) == []
    assert report == {'seen': 2, 'unsupported': 1, 'failed': 1}
    assert not ydl.requests


def test_extensionless_track_detected_from_text(tmp_path):
    url = 'https://example.org/captions.php?language=en'
    ydl = Downloader({url: VTT})
    tracks = subtitles.download_subtitles(ydl, {}, tmp_path, [{'url': url, 'language': 'en'}])
    assert len(tracks) == 1
    assert Path(tracks[0]['path']).suffix == '.vtt'


def test_styled_body_beats_placeholder_extension_and_sprites_are_not_captions(tmp_path):
    styled, sprite = 'https://example.org/styled.vtt', 'https://example.org/preview.vtt'
    preview = VTT.replace(b'Hello from subtitles', b'strip.jpg#xywh=0,0,320,180')
    ydl = Downloader({styled: ASS, sprite: preview})
    report = {}
    tracks = subtitles.download_subtitles(ydl, {}, tmp_path, [{'url': sprite}, {'url': styled}], report)
    assert len(tracks) == 1 and Path(tracks[0]['path']).suffix == '.ass'
    assert report['failed'] == 1


def test_auto_only_captions_reported_and_not_requested(tmp_path):
    report = {}
    assert subtitles.download_subtitles(Downloader({}), {'automatic_captions': {'en': [{}]}}, tmp_path,
                                        subtitle_report=report) == []
    assert subtitles.subtitle_result([], report)['subtitle_status'] == 'unavailable'


@pytest.fixture
def video(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('FFmpeg tools required')
    path = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'color=black:s=160x120:r=10:d=3',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-y', str(path)], check=True, capture_output=True)
    return path


def test_muxes_soft_subtitles_with_timing_language_and_english_default(video, tmp_path):
    english, french = tmp_path / 'en.vtt', tmp_path / 'fr.srt'
    english.write_bytes(VTT)
    french.write_bytes(SRT)
    output = tmp_path / 'saved.mp4'
    report = {'seen': 2}
    result = public_download.save_media([video], 'video', '720', output, [
        {'path': str(french), 'language': 'fr', 'label': 'French', 'default': True},
        {'path': str(english), 'language': 'en', 'label': 'English'}], report)
    assert result == {'subtitle_status': 'included', 'subtitle_count': 2, 'subtitle_languages': ['eng', 'fra']}
    saved = public_download.probe(output)
    subs = [s for s in saved if s['codec_type'] == 'subtitle']
    assert [s['codec_name'] for s in subs] == ['mov_text', 'mov_text']
    assert [s['disposition']['default'] for s in subs] == [1, 0]
    assert {s['codec_type'] for s in saved} == {'video', 'audio', 'subtitle'}
    text = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-map', '0:s:0', '-f', 'srt', '-'],
                          check=True, capture_output=True, text=True).stdout
    assert '00:00:00,500 --> 00:00:01,750' in text
    assert 'Hello from subtitles' in text


def test_preserves_embedded_ass_as_selectable_mp4_text(video, tmp_path):
    ass = tmp_path / 'embedded.ass'
    ass.write_bytes(ASS)
    original = tmp_path / 'embedded.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-i', str(video), '-i', str(ass), '-map', '0:v', '-map', '0:a',
                    '-map', '1:s', '-c', 'copy', '-metadata:s:s:0', 'language=eng', str(original)],
                   check=True, capture_output=True)
    output = tmp_path / 'saved.mp4'
    assert public_download.save_media([original], 'video', '720', output)['subtitle_count'] == 1
    assert [s for s in public_download.probe(output) if s['codec_type'] == 'subtitle'][0]['codec_name'] == 'mov_text'


def test_failed_or_missing_subtitle_keeps_valid_video(video, tmp_path):
    output = tmp_path / 'saved.mp4'
    result = public_download.save_media([video], 'video', '720', output,
                                      [{'path': str(tmp_path/'missing.vtt'), 'language': 'en'}], {'seen': 1})
    assert result == {'subtitle_status': 'unavailable', 'subtitle_count': 0, 'subtitle_languages': []}
    assert {s['codec_type'] for s in public_download.probe(output)} == {'video', 'audio'}


def test_mux_failure_discards_partial_output_and_preserves_video(video, tmp_path, monkeypatch):
    caption = tmp_path / 'en.vtt'
    caption.write_bytes(VTT)
    output = tmp_path / 'saved.mp4'
    run = subprocess.run
    attempts = []

    def fail_subtitle_mux(args, **kwargs):
        if args[0] == 'ffmpeg':
            attempts.append(args)
            if '-c:s' in args:
                output.write_bytes(b'partial broken mp4')
                return subprocess.CompletedProcess(args, 1, '', 'untrusted details')
            assert not output.exists()
        return run(args, **kwargs)

    monkeypatch.setattr(public_download.subprocess, 'run', fail_subtitle_mux)
    result = public_download.save_media([video], 'video', '720', output,
                                      [{'path': str(caption), 'language': 'en'}], {'seen': 1})
    assert result['subtitle_status'] == 'unavailable'
    assert len(attempts) == 2
    assert {s['codec_type'] for s in public_download.probe(output)} == {'video', 'audio'}


def test_unsupported_embedded_bitmap_track_is_reported(video, tmp_path, monkeypatch):
    probe = public_download.probe

    def with_bitmap(path):
        streams = probe(path)
        if Path(path) == video:
            streams.append({'index': 8, 'codec_type': 'subtitle', 'codec_name': 'hdmv_pgs_subtitle'})
        return streams

    monkeypatch.setattr(public_download, 'probe', with_bitmap)
    result = public_download.save_media([video], 'video', '720', tmp_path/'saved.mp4')
    assert result['subtitle_status'] == 'unavailable'
    assert result['subtitle_count'] == 0


@pytest.mark.parametrize('metadata', [{'subtitles': []}, {'subtitles': {'en': None}},
                                     {'subtitles': {'en': [None, {}, {'url': 7}]}},
                                     {'subtitles': {'en': [{'url': 'https://example.org/en.vtt', 'http_headers': []}]},
                                      'http_headers': []}])
def test_malformed_subtitle_metadata_is_best_effort(tmp_path, metadata):
    subtitles.download_subtitles(Downloader({'https://example.org/en.vtt': VTT}), metadata, tmp_path,
                                 extra_candidates='unexpected string', subtitle_report={})


def test_public_ydl_sanitizes_optional_metadata_before_processing_video():
    info = {'id': 'demo', 'title': 'Demo', 'url': 'https://example.org/video.mp4',
            'ext': 'mp4', 'protocol': 'https', 'vcodec': 'h264', 'acodec': 'aac',
            'subtitles': {'en': None, 'fr': [{'url': 'http://[invalid/captions'}]},
            'automatic_captions': ['malformed']}
    with public_download.PublicYoutubeDL({'quiet': True, 'check_formats': False}) as ydl:
        processed = ydl.process_video_result(info, download=False)
    assert processed['url'] == 'https://example.org/video.mp4'
    assert processed['subtitles'] == processed['automatic_captions'] == {}
    assert processed['_mediahub_subtitle_invalid'] is True


def test_actual_output_controls_status_and_count():
    assert subtitles.subtitle_result([], {})['subtitle_status'] == 'none'
    result = subtitles.subtitle_result([{'codec_type': 'subtitle', 'tags': {'language': 'eng'}}], {'failed': 1})
    assert result == {'subtitle_status': 'partial', 'subtitle_count': 1, 'subtitle_languages': ['eng']}


def test_fetch_collects_subtitles_in_same_ydl_session(tmp_path):
    class Extractor(Downloader):
        def __init__(self, options):
            super().__init__({'https://example.org/en.vtt': VTT})
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def add_info_extractor(self, extractor):
            pass
        def extract_info(self, *args, **kwargs):
            return {'title': 'Demo', 'protocol': 'https', 'subtitles': {'en': [{'url': 'https://example.org/en.vtt'}]}}
        def dl(self, name, stream):
            Path(name).write_bytes(b'video')
            return True, None
    tracks, report = [], {}
    title, paths = public_download.fetch('https://example.org/watch', 'video', '720', tmp_path,
                                        ydl_type=Extractor, subtitle_tracks=tracks, subtitle_report=report)
    assert title == 'Demo' and len(paths) == len(tracks) == 1
    assert report == {'seen': 1}
