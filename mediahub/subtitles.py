"""Bounded public subtitle downloads and safe metadata for saved text tracks."""
import re
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from yt_dlp.networking import Request

from .diagnostics import emit
from .links import public_page

MAX_TRACKS = 8
MAX_TRACK_BYTES = 4 * 1024**2
MAX_TOTAL_BYTES = 16 * 1024**2
SUBTITLE_SECONDS = 45
TEXT_FORMATS = {'vtt': 'webvtt', 'srt': 'srt', 'ass': 'ass', 'ssa': 'ass'}
UNSUPPORTED_FORMATS = {'json3', 'srv1', 'srv2', 'srv3', 'ttml', 'dfxp', 'lrc', 'm3u8', 'mpd', 'sup', 'idx', 'sub'}
TEXT_CODECS = {'subrip', 'ass', 'ssa', 'webvtt', 'mov_text', 'text', 'microdvd',
               'sami', 'subviewer', 'subviewer1', 'mpl2', 'jacosub', 'pjs', 'realtext'}
LANGUAGES = {'en': 'eng', 'ja': 'jpn', 'es': 'spa', 'fr': 'fra', 'de': 'deu',
             'it': 'ita', 'pt': 'por', 'ar': 'ara', 'zh': 'zho', 'ko': 'kor',
             'ru': 'rus', 'hi': 'hin', 'id': 'ind', 'th': 'tha', 'vi': 'vie',
             'tr': 'tur', 'pl': 'pol', 'nl': 'nld', 'uk': 'ukr', 'ms': 'msa'}


def clean_label(value):
    return re.sub(r'[\x00-\x1f\x7f]', '', str(value or '')).strip()[:160]


def language_code(value):
    value = str(value or 'und').lower().replace('_', '-')
    return value if re.fullmatch(r'[a-z]{2,3}(?:-[a-z0-9]{2,8}){0,3}', value) else 'und'


def mp4_language(value):
    base = language_code(value).split('-')[0]
    return LANGUAGES.get(base, base if len(base) == 3 else 'und')


def track_priority(track):
    english = language_code(track.get('language')).split('-')[0] in ('en', 'eng')
    return (not english, not bool(track.get('default')), track.get('language', 'und'))


def add_issue(report, reason, count=1):
    report[reason] = int(report.get(reason, 0)) + count


def normalize_subtitle_info(info):
    """Sanitize optional extractor metadata before yt-dlp iterates its tracks."""
    if not isinstance(info, dict):
        return info
    invalid = bool(info.get('_mediahub_subtitle_invalid'))
    for key in ('subtitles', 'automatic_captions'):
        original = info.get(key)
        if original is None:
            continue
        clean = {}
        if not isinstance(original, dict):
            invalid = True
        else:
            for language, variants in original.items():
                if not isinstance(language, str) or not isinstance(variants, (list, tuple)):
                    invalid = True
                    continue
                valid = []
                for variant in variants:
                    if (not isinstance(variant, dict) or not isinstance(variant.get('url'), str)
                            or not variant['url'] or not isinstance(variant.get('ext', ''), (str, type(None)))):
                        invalid = True
                        continue
                    try:
                        if len(variant['url']) > 8000:
                            raise ValueError()
                        public_page(variant['url'])
                    except (TypeError, ValueError):
                        invalid = True
                        continue
                    valid.append(dict(variant))
                if valid:
                    clean[language] = valid
        info[key] = clean
    if invalid:
        info['_mediahub_subtitle_invalid'] = True
    return info


def subtitle_result(streams, report=None):
    """Describe only subtitle streams actually present in the completed file."""
    report = report if report is not None else {}
    saved = [stream for stream in streams if stream.get('codec_type') == 'subtitle']
    languages = list(dict.fromkeys(language_code(s.get('tags', {}).get('language')) for s in saved))
    missing = any(report.get(key, 0) for key in ('failed', 'unsupported', 'omitted'))
    status = ('partial' if missing else 'included') if saved else (
        'unavailable' if report.get('seen', 0) or missing else 'none')
    result = {'subtitle_status': status, 'subtitle_count': len(saved), 'subtitle_languages': languages}
    report.update(result)
    return result


def _extension(candidate):
    ext = str(candidate.get('ext') or '').lower()
    if not ext:
        try:
            ext = Path(urlsplit(candidate.get('url') or '').path).suffix.lower().lstrip('.')
        except (TypeError, ValueError):
            return ''
    return ext


def _subtitle_format(body, hint):
    # Parse format markers, never execute HTML or unwrap a site's encoded payload.
    try:
        text = body.decode('utf-8-sig')
    except UnicodeDecodeError:
        return ''
    if '\x00' in text or re.search(r'(?is)^\s*(?:<!doctype\s+html|<html\b)', text):
        return ''
    if re.match(r'^WEBVTT(?:[ \t\r\n]|$)', text):
        # Seek-preview sprite sheets also use timed WebVTT. They must not
        # become the default subtitle or count as saved dialogue.
        if '-->' not in text or re.search(r'(?im)^[ \t]*\S+#xywh=(?:pixel:)?\d+,\d+,\d+,\d+[ \t\r]*$', text):
            return ''
        return 'vtt'
    if re.search(r'(?im)^\[Events\]\s*$', text) and re.search(r'(?im)^Dialogue:', text):
        return 'ssa' if hint == 'ssa' else 'ass'
    if re.search(r'(?m)^[ \t]*\d{1,2}:\d{2}:\d{2}[,.]\d{3}\s+-->\s+\d{1,2}:\d{2}:\d{2}[,.]\d{3}', text):
        return 'srt'
    return ''


def download_subtitles(ydl, info, scratch, extra_candidates=None, subtitle_report=None):
    """Fetch up to eight manual text tracks through the caller's public session.

    Each returned record contains an absolute path, language, label and default.
    Failures are optional-media diagnostics: they never turn a saved video into
    a failed job. The caller's existing socket/redirect guards remain in force.
    """
    report = subtitle_report if subtitle_report is not None else {}
    info = normalize_subtitle_info(info if isinstance(info, dict) else {})
    if info.get('_mediahub_subtitle_invalid'):
        add_issue(report, 'failed')
        emit('subtitles', 'The source returned malformed subtitle metadata; valid video and subtitle tracks will still be saved.')
    choices = []
    subtitles = info.get('subtitles') or {}
    if not isinstance(subtitles, dict):
        subtitles = {}
        add_issue(report, 'unsupported')
        emit('subtitles', 'The source returned unsupported subtitle metadata; continuing with the video.')
    for language, versions in list(subtitles.items())[:128]:
        if not isinstance(versions, (list, tuple)):
            add_issue(report, 'unsupported')
            continue
        usable = [candidate for candidate in versions if isinstance(candidate, dict) and isinstance(candidate.get('url'), str) and candidate['url']]
        if not usable:
            continue
        # Extractors often offer several serializations of the same language.
        candidate = min(usable, key=lambda item: list(TEXT_FORMATS).index(_extension(item))
                        if _extension(item) in TEXT_FORMATS else len(TEXT_FORMATS))
        source_headers = info.get('http_headers') if isinstance(info.get('http_headers'), dict) else {}
        headers = candidate.get('http_headers') if isinstance(candidate.get('http_headers'), dict) else {}
        choices.append({**candidate, 'language': language,
                        'label': candidate.get('name') or language,
                        'http_headers': {**source_headers, **headers}})
    if isinstance(extra_candidates, (list, tuple)):
        choices.extend(item for item in extra_candidates[:128] if isinstance(item, dict) and isinstance(item.get('url'), str) and item['url'])
    unique = []
    seen = set()
    for candidate in choices:
        url = candidate['url']
        if not isinstance(url, str) or url in seen:
            continue
        seen.add(url)
        unique.append({**candidate, 'language': language_code(candidate.get('language')),
                       'label': clean_label(candidate.get('label') or candidate.get('name') or candidate.get('language'))})
    add_issue(report, 'seen', len(unique))
    if not unique:
        if info.get('automatic_captions'):
            add_issue(report, 'unsupported')
            emit('subtitles', 'Only automatic captions were advertised; no manual subtitle track was available.')
        return []
    unique.sort(key=track_priority)
    if len(unique) > MAX_TRACKS:
        add_issue(report, 'omitted', len(unique) - MAX_TRACKS)
        emit('subtitles', f'Subtitle limit: keeping up to {MAX_TRACKS} tracks, prioritising English and default tracks.')
    result, total = [], 0
    deadline = time.monotonic() + SUBTITLE_SECONDS
    for index, candidate in enumerate(unique[:MAX_TRACKS]):
        ext = _extension(candidate)
        if ext in UNSUPPORTED_FORMATS or candidate.get('protocol') not in (None, 'http', 'https') or candidate.get('fragments'):
            add_issue(report, 'unsupported')
            emit('subtitles', 'A subtitle track uses an unsupported format or segmented transport; the video will still be saved.')
            continue
        path = None
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or total >= MAX_TOTAL_BYTES:
                raise TimeoutError()
            if len(candidate['url']) > 8000:
                raise ValueError()
            url = public_page(candidate['url'])
            request = Request(url, headers=candidate.get('http_headers') or {},
                              extensions={'timeout': min(10, remaining)})
            with ydl.urlopen(request) as response:
                public_page(response.url)
                if getattr(response, 'status', 200) != 200:
                    raise ValueError()
                content_length = response.headers.get('Content-Length')
                if content_length and int(content_length) > min(MAX_TRACK_BYTES, MAX_TOTAL_BYTES-total):
                    raise ValueError()
                chunks, size = [], 0
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError()
                    chunk = response.read(min(64 * 1024, MAX_TRACK_BYTES-size+1, MAX_TOTAL_BYTES-total+1))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                    total += len(chunk)
                    if size > MAX_TRACK_BYTES or total > MAX_TOTAL_BYTES:
                        raise ValueError()
                body = b''.join(chunks)
            # Some renderers give the real ASS file the placeholder's VTT
            # extension. Select only a supported format verified by its body.
            ext = _subtitle_format(body, ext)
            if not ext:
                raise ValueError()
            path = Path(scratch) / f'subtitle-{index}.{ext}'
            path.write_bytes(body)
            result.append({'path': str(path.resolve()), 'language': candidate['language'],
                           'label': candidate['label'], 'default': bool(candidate.get('default'))})
            emit('subtitles', f'Saved subtitle track {len(result)}; language={candidate["language"]}; format={ext}; bytes={len(body)}.')
        except Exception as exc:
            # Exception strings can contain signed URLs or response bodies.
            if path:
                with suppress(OSError):
                    path.unlink(missing_ok=True)
            add_issue(report, 'failed')
            reason = 'timeout' if isinstance(exc, TimeoutError) else 'request or subtitle validation failed'
            emit('subtitles', f'Subtitle track unavailable ({reason}); the video will still be saved.')
    return result
