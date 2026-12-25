"""Small, redacted reports for sharing download and browser failures."""
import argparse
from datetime import datetime, timezone
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

STAGES = {
    'setup': 'Checking download setup', 'extract': 'Reading the video page',
    'browser_start': 'Starting Chromium', 'page': 'Loading the page',
    'player': 'Looking for the player', 'record': 'Recording playback',
    'download': 'Downloading media', 'subtitles': 'Saving subtitles', 'convert': 'Finishing the file',
    'complete': 'Complete', 'retry': 'Waiting to retry',
}
LOG_LIMIT = 96 * 1024
BROWSER_CHECK_TIMEOUT = 50


def redact(text):
    text = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', str(text))
    text = re.sub(r'(?im)^.*(?:authorization|set-cookie|cookie|password|passwd|secret|access[_-]?token|api[_-]?key)\s*[\"\x27]?\s*[:=].*$', '[credential detail omitted]', text)
    def url(match):
        try:
            parsed = urlsplit(match[0])
            return f'{parsed.scheme}://{parsed.hostname or "[host]"}/[link-omitted]'
        except ValueError:
            return '[link omitted]'
    text = re.sub(r'https?://[^\s<>"\x27]+', url, text)
    text = re.sub(r'(?:blob:|data:)[^\s<>"\x27]+', '[inline media omitted]', text)
    text = re.sub(r'(?i)\b(?:bearer|basic)\s+[\w+/=.-]+', '[credential omitted]', text)
    text = re.sub(r'/(?:home|Users)/[^/\s]+', '~', text)
    text = text.replace(str(Path.home()), '~')
    lines = []
    for line in text.splitlines():
        if line.startswith(('TITLE:', 'RESULT:')):
            continue
        lines.append(line[:2000] + (' [line shortened]' if len(line) > 2000 else ''))
    return '\n'.join(lines)


def event(stage, message, **fields):
    return 'DIAG:' + json.dumps({'at': time.time(), 'stage': stage,
                                 'message': redact(message), **fields}, ensure_ascii=True)


def emit(stage, message, **fields):
    print(event(stage, message, **fields), file=sys.stderr, flush=True)


def append_event(path, stage, message, **fields):
    try:
        with path.open('a') as output:
            output.write(event(stage, message, **fields) + '\n')
    except OSError:
        # Logging must not replace the original failure (for example a full
        # disk), or fail a job removed immediately after it completed.
        pass


def _attempt_start(line):
    if line.startswith(b'DIAG:'):
        try:
            entry = json.loads(line[5:])
            return (isinstance(entry, dict) and entry.get('stage') == 'setup'
                    and isinstance(entry.get('message'), str)
                    and entry['message'].startswith('Download started.'))
        except (ValueError, UnicodeDecodeError):
            return False
    # Some older/exported logs already have their event timestamps formatted.
    return bool(re.match(rb'^\[[^\]\r\n]+\] Checking download setup: Download started\.', line))


def _latest_attempt(raw, truncated):
    lines = raw.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines) if _attempt_start(line)]
    if starts:
        if truncated:
            notice = '[Showing latest download attempt. Earlier log content omitted; total attempt count unavailable in retained tail.]'
        else:
            omitted = len(starts) - 1
            notice = (f'[Showing latest download attempt. Earlier attempts omitted: {omitted}.]'
                      if omitted else '[Showing latest download attempt.]')
        return notice.encode() + b'\n' + b''.join(lines[starts[-1]:])
    if truncated:
        # Never join an old run's beginning to an unrelated run's final error.
        notice = '[Middle of long log omitted; showing retained tail only. Latest download attempt start not retained.]'
        return notice.encode() + b'\n' + raw
    return raw


def read_log(path, latest_attempt=False):
    try:
        with path.open('rb') as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(0)
            if latest_attempt:
                truncated = size > LOG_LIMIT
                offset = max(0, size - LOG_LIMIT)
                stream.seek(max(0, offset - 1))
                line_boundary = not offset or stream.read(1) == b'\n'
                raw = stream.read(LOG_LIMIT)
                if truncated and not line_boundary:
                    # The first bytes may be the middle of a JSON event or URL.
                    raw = raw.split(b'\n', 1)[-1] if b'\n' in raw else b''
                raw = _latest_attempt(raw, truncated)
            elif size <= LOG_LIMIT:
                raw = stream.read(LOG_LIMIT)
            else:
                beginning = stream.read(8192).rsplit(b'\n', 1)[0]
                stream.seek(max(0, size - LOG_LIMIT + 8192))
                ending = stream.read(LOG_LIMIT - 8192).split(b'\n', 1)[-1]
                raw = beginning + b'\n[Middle of long log omitted]\n' + ending
        lines = []
        for line in raw.decode(errors='replace').splitlines():
            if line.startswith('DIAG:'):
                try:
                    entry = json.loads(line[5:])
                    stamp = datetime.fromtimestamp(entry['at'], timezone.utc).isoformat(timespec='seconds')
                    line = f'[{stamp}] {STAGES.get(entry["stage"], entry["stage"])}: {entry["message"]}'
                except (ValueError, TypeError, KeyError, OverflowError, OSError):
                    pass
            lines.append(line)
        return redact('\n'.join(lines))
    except OSError:
        return 'No log has been written yet.'


def browser_tools():
    binary = next((path for name in ('google-chrome', 'chromium-browser', 'chromium')
                   if (path := shutil.which(name))), None)
    return binary, shutil.which('chromedriver')


def binary_version(binary, flag='--version'):
    if not binary:
        return 'missing'
    try:
        result = subprocess.run([binary, flag], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=3)
        lines = result.stdout.strip().splitlines()
        return redact((lines[0] if lines else 'no version output')[:500]) + (f' (exit {result.returncode})' if result.returncode else '')
    except (OSError, subprocess.TimeoutExpired) as exc:
        return redact(f'{type(exc).__name__}: {exc}')


@lru_cache(maxsize=1)
def runtime_info():
    browser, driver = browser_tools()
    try:
        downloader = version('yt-dlp')
    except PackageNotFoundError:
        downloader = 'missing'
    try:
        revision = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'],
                                           cwd=Path(__file__).resolve().parents[1], stderr=subprocess.DEVNULL,
                                           timeout=2, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        revision = 'unknown'
    return '\n'.join([
        f'Media Hub revision: {revision}', f'System: {sys.platform} {platform.machine()}',
        f'Python: {platform.python_version()}', f'yt-dlp: {downloader}',
        f'Chromium: {binary_version(browser)}', f'ChromeDriver: {binary_version(driver)}',
        f'FFmpeg: {binary_version(shutil.which("ffmpeg"), "-version")}',
        f'Browser executable: {browser or "missing"}', f'Driver executable: {driver or "missing"}',
    ])


def report(store, job=None, workers=None):
    import shutil
    queue = store.summary()
    lines = ['MEDIA HUB DIAGNOSTICS', 'Report time (UTC): ' + datetime.now(timezone.utc).isoformat(timespec='seconds'),
             'Link paths, queries, media titles and credential headers are omitted. Review before sharing.',
             '', runtime_info(), f'Free storage: {shutil.disk_usage(store.root).free // (1024**2)} MB',
             f'Queue paused: {queue["paused"]}', f'Simultaneous downloads: {queue["parallel_downloads"]}']
    for name, running in (workers or {}).items():
        lines.append(f'{name}: {"running" if running else "stopped"}')
    if job:
        lines.extend(['', f'Job: {job["id"]}', f'Site: {urlsplit(job["url"]).hostname or "unknown"}',
                      f'Active source: {urlsplit(job.get("active_url") or job["url"]).hostname or "unknown"}',
                      f'Mode: {job.get("mode", "auto")}', f'Format: {job["kind"]} {job["quality"]}',
                      f'Subtitles: {job.get("subtitle_status", "unknown")}; saved tracks={job.get("subtitle_count", 0)}',
                      f'Automatic retries: {job.get("retry_count", 0)}/3',
                      f'Status: {job["status"]}', f'Last stage: {STAGES.get(job.get("stage"), "Not recorded (older job or waiting)")}',
                      f'Stage began (UTC): {datetime.fromtimestamp(job["stage_at"], timezone.utc).isoformat(timespec="seconds") if job.get("stage_at") else "not recorded"}',
                      f'Error: {job["error"] or "none"}', '', 'DOWNLOAD LOG',
                      read_log(store.root / 'downloads' / job['id'] / 'download.log', latest_attempt=True)])
    check = store.root / 'browser-check.log'
    if check.exists():
        lines.extend(['', 'LAST BROWSER SETUP CHECK', read_log(check)])
    else:
        lines.extend(['', 'Browser setup has not been tested. Use Check browser setup in Diagnostics.'])
    if (store.root/'series-discovery.log').exists():
        lines.extend(['', 'LAST SERIES LINK SEARCH', read_log(store.root/'series-discovery.log')])
    searches = sorted(store.root.glob('anime-search-*.log'), key=lambda path:path.stat().st_mtime, reverse=True)
    for path in searches[:3]:
        lines.extend(['', 'RECENT ANIME SOURCE SEARCH', read_log(path)[-8000:]])
    return redact('\n'.join(lines)) + '\n'


def stop_process(process):
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    process.wait()


def check_browser(root):
    """Use the production startup path, with a local test page and a hard limit."""
    runtime_info.cache_clear()
    ok = False
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        scratch = Path(tmp)
        log = scratch / 'check.log'
        with log.open('w') as output:
            output.write(event('browser_start', 'Browser setup check started (50 second limit).') + '\n')
            output.flush()
            try:
                process = subprocess.Popen([sys.executable, '-m', 'mediahub.browser_probe', '--check', str(scratch)],
                                           stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    ok = process.wait(timeout=BROWSER_CHECK_TIMEOUT) == 0
                except subprocess.TimeoutExpired:
                    output.write(event('browser_start', 'Browser setup check timed out. The browser process was stopped.') + '\n')
                finally:
                    stop_process(process)
            except OSError as exc:
                output.write(event('browser_start', str(exc)) + '\n')
        message = 'Browser started and page scripting passed.' if ok else 'Browser setup failed. Save or copy this report to identify the cause.'
        append_event(log, 'browser_start', message)
        # Only the redacted log survives the temporary browser session.
        target = root / 'browser-check.log'
        target.write_text(read_log(log) + '\n')
        target.chmod(0o600)
    return {'ok': ok, 'message': message}


if __name__ == '__main__':
    from .store import Store
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--latest', action='store_true', help='Include the most recent failed job, or the newest job.')
    parser.add_argument('--check-browser', action='store_true', help='Test local Chromium startup first.')
    args = parser.parse_args()
    root = Path(os.environ.get('MEDIAHUB_DATA_DIR', '~/.local/share/mediahub')).expanduser()
    store = Store(root)
    if args.check_browser:
        check_browser(root)
    jobs = store.list(5000) if args.latest else []
    failed = [job for job in jobs if job['status'] == 'failed']
    chosen = max(failed or jobs, key=lambda job: job['created'], default=None)
    print(report(store, chosen), end='')
