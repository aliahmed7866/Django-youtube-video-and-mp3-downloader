import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from urllib.parse import urlsplit

from .organize import organize
from .links import social_host
from .diagnostics import STAGES, append_event
from .transfer_policy import FRAGMENT_WORKERS, MAX_PARALLEL, temporary_failure
from .subtitle_status import subtitle_metadata


def command(job, directory, fallback=None):
    host = urlsplit(job['url']).hostname or ''
    browser = fallback == 'browser' or job.get('mode') == 'browser'
    if not social_host(host) or browser:
        args = [sys.executable, '-m', 'mediahub.public_download', job['kind'], job['quality'],
                str(directory.resolve()), job['url']]
        return args + (['browser'] if browser else [])
    args = [sys.executable, '-m', 'yt_dlp', '--ignore-config', '--no-playlist',
            '--use-extractors', 'Youtube,TikTok,vm[.]tiktok,Instagram,twitter',
            '--playlist-items', '1', '--no-live-from-start', '--match-filter', '!is_live', '--js-runtimes', 'node',
            '--socket-timeout', '20', '--retries', '3', '--fragment-retries', '3',
            '--max-filesize', '2G', '--newline', '--no-colors', '--progress',
            '--concurrent-fragments', str(FRAGMENT_WORKERS), '--abort-on-unavailable-fragments',
            '--progress-delta', '0.5',
            '--progress-template', 'download:PROGRESS:%(progress._percent_str)s|%(progress.speed)s',
            '--print', 'before_dl:TITLE:%(title)j',
            '--print', 'after_move:RESULT:%()j', '--no-simulate',
            '-o', str(directory / '%(title).150B [%(id)s].%(ext)s')]
    if fallback:
        args += ['--extractor-args', f'twitter:api={fallback}']
    if job['kind'] == 'audio':
        args += ['-f', 'bestaudio/best', '-x', '--audio-format', 'mp3', '--audio-quality', job['quality']+'K']
    else:
        height = job['quality']
        if host in ('tiktok.com', 'instagram.com', 'x.com', 'twitter.com') or host.endswith(('.tiktok.com', '.instagram.com', '.x.com', '.twitter.com')):
            selectors = []
            for dimension_filter in (f'[width<={height}]', f'[height<={height}]', '[width=?0][height=?0]'):
                video = f'bv{dimension_filter}[ext=mp4]'
                combined = f'b{dimension_filter}[ext=mp4]'
                selectors.extend((f'{video}+ba[ext=m4a]', combined))
            if host in ('x.com', 'twitter.com') or host.endswith(('.x.com', '.twitter.com')):
                selectors.extend(f'bv{cap}[ext=mp4]' for cap in (f'[width<={height}]', f'[height<={height}]', '[width=?0][height=?0]'))
            formats = '/'.join(selectors)
        else:
            formats = f'bv*[height<={height}][ext=mp4]+ba[ext=m4a]/b[height<={height}][ext=mp4]'
        args += ['-f', formats, '--merge-output-format', 'mp4']
        # Complete subtitles after the media pass without turning an optional
        # caption failure into a failed video download.
        args[2:3] = ['mediahub.social_download', job['quality']]
    return args + ['--', job['url']]


def is_x_url(url):
    host = (urlsplit(url).hostname or '').lower()
    return host in ('x.com', 'twitter.com') or host.endswith(('.x.com', '.twitter.com'))


def social_source_missing(message):
    # Match the extractor's error message. URLs and page titles in the rest
    # of the log must not turn an access or network failure into a retry.
    errors = [line.lower() for line in message.splitlines() if line.startswith('ERROR:')]
    return bool(errors) and all(re.search(
        r': (?:there is no video in this (?:tweet|post)|no video (?:could be )?found'
        r'|no (?:video )?formats found)[.!]?$', line) for line in errors)


def friendly_error(message):
    # Browser startup logs can mention DRM drivers or old failed requests. Use
    # the downloader's final error when present, not incidental diagnostic text.
    errors = [line for line in message.splitlines() if line.startswith('ERROR:')]
    lower = (errors[-1] if errors else message).lower()
    if 'no downloader output for' in lower:
        return message.splitlines()[-1][:700]
    if 'browser command timed out' in lower:
        return 'The browser stopped responding. Open Diagnostics and run Check browser setup, then save the log.'
    if 'only supports chrome version' in lower or 'version mismatch' in lower:
        return 'Chromium and ChromeDriver versions do not match. Run pkg upgrade in Termux, then Check browser setup in Diagnostics.'
    if 'verification or captcha' in lower:
        return 'This site is showing a browser verification page. Open Diagnostics and save the log to identify where it stopped.'
    if 'browser playback needs chromium' in lower:
        return 'Enable browser playback in Termux, then retry this player. See Browser playback below.'
    if 'browser could not activate play' in lower:
        return 'The player loaded, but another element kept blocking Play. Open Diagnostics for the click and overlay details.'
    if 'no recognised player controls during discovery' in lower:
        return 'No video or recognised Play control appeared. Try another episode source and share its page link with Diagnostics.'
    if 'player controls were found, but no video appeared' in lower:
        return 'Media Hub found player controls, but the video did not load. Open Diagnostics to see the player and server attempts, or change the episode source.'
    if 'browser-only stream loaded' in lower:
        return 'The player loaded a browser-only stream, but no downloadable manifest or complete file was found. Automatic recording is limited to 5-minute clips / 32 MB. Try another server or import a screen recording.'
    if 'browser found no reusable video' in lower:
        return 'Browser playback found no reusable video within its search window. Open Diagnostics to see whether the page or player loaded; you can also import an Android screen recording.'
    if 'browser playback could not start' in lower or 'session not created' in lower or 'browser playback timed out' in lower:
        return 'Browser playback could not finish. Open Diagnostics, run Check browser setup, and save the log.'
    if 'public internet' in lower:
        return 'This link points to a local or private network. Use a public video page.'
    if 'drm' in lower:
        return 'This video uses DRM. Media Hub can save unprotected public video.'
    if re.search(r'\bhttp(?: error)? (?:401|402)\b', lower) or any(
            word in lower for word in ('login required', 'requires login', 'private video', 'sign in', 'log in', 'login_required',
                                      'members only', 'members-only', 'subscriber', 'subscription', 'premium',
                                      'paywall', 'password')):
        return 'This site requires account verification, payment or permission, or blocks public downloads.'
    if 'media request rejected (http 403)' in lower:
        return 'The media server refused the download (HTTP 403). Open Diagnostics to see the browser attempt and the last failed request.'
    if re.search(r'\bhttp(?: error)? 403\b', lower):
        return 'The server refused this request (HTTP 403). This alone does not establish a login or payment requirement. Open Diagnostics for details.'
    if 'browser media transfer failed' in lower and 'cors' in lower:
        return 'The player was found, but the browser could not read its download response. Try another server; Diagnostics has the network and browser access details.'
    if any(term in lower for term in ('no valid media manifest', 'invalid media manifest', 'invalid browser manifest', 'response data has no m3u header')):
        return 'The player returned an invalid video playlist. Media Hub could not find a usable alternative. Change the episode source; Diagnostics shows which candidates failed.'
    if 'no audio track' in lower:
        return 'This clip has no audio track. Choose Video to save it.'
    if '2 gb' in lower:
        return 'This download did not finish within the 2 GB source limit. Try a smaller rendition.'
    if 'empty media response' in lower or 'rate-limit' in lower or 'http error 429' in lower:
        return 'The platform is limiting access. Try the public video again later.'
    if 'live video' in lower or 'live stream' in lower or 'is live' in lower:
        return 'This is a live stream. Try the recording after it ends.'
    if any(word in lower for word in ('unsupported url', 'no video', 'not a video', 'no downloadable',
                                      'unsupported media', 'no formats found')):
        return 'This page has no downloadable video that Media Hub can read. Try the video player’s own share link.'
    if 'requested format' in lower and ('not available' in lower or 'unavailable' in lower):
        return 'No stream matched this format. For MP4, try a higher video quality. MP3 requires an audio track.'
    if 'not available' in lower or 'unavailable' in lower or 'removed' in lower:
        return 'This video or format is unavailable. Try another video or a lower quality.'
    if any(word in lower for word in ('timed out', 'connection', 'certificate', 'failed to resolve')):
        return 'Could not connect to the video platform. Check your connection and retry. If it continues, update yt-dlp.'
    if 'no space' in lower:
        return 'Your device has run out of space. Remove saved downloads or free storage, then retry.'
    if 'error:' in lower:
        return 'The platform could not complete this download. Retry or update yt-dlp; technical details are in the download log.'
    return message[-700:]


class TemporaryDownloadError(RuntimeError):
    def __init__(self, cause, sources):
        super().__init__(str(cause))
        self.sources = sources


class Worker:
    def __init__(self, store, idle_timeout=180):
        self.store = store
        self.idle_timeout = idle_timeout
        self.backlog_delay = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True, name='downloads')

    def start(self, backlog_delay=0):
        self.store.recover()
        if backlog_delay:
            with self.store.connect() as db:
                if db.execute("SELECT 1 FROM jobs WHERE status='queued' LIMIT 1").fetchone():
                    self.backlog_delay = backlog_delay
        self.thread.start()

    def run(self):
        if self.backlog_delay and self.stop.wait(self.backlog_delay):
            return
        # Never claim work ahead of a free slot. Queue and collection pauses
        # must take effect without draining a second, in-memory queue.
        pending = set()
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL, thread_name_prefix='download') as pool:
            while not self.stop.is_set():
                while len(pending) < MAX_PARALLEL and not self.stop.is_set():
                    job = self.store.claim(running=len(pending))
                    if not job:
                        break
                    pending.add(pool.submit(self.process, job))
                if not pending:
                    self.stop.wait(1)
                    continue
                done, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
                for future in done:
                    future.result()

    def process(self, job):
        try:
            self.download(job)
        except Exception as exc:
            retry_sources = exc.sources if isinstance(exc, TemporaryDownloadError) and not self.stop.is_set() else []
            scheduled = self.store.fail_attempt(job['id'], friendly_error(str(exc)), retry_sources)
            if scheduled:
                count, delay = scheduled
                append_event(self.store.root / 'downloads' / job['id'] / 'download.log', 'retry',
                             f'Automatic retry {count} of 3 scheduled in {delay}s.')
        finally:
            # Cancellation may have raced with begin_source or a failed child.
            with self.store.connect() as db:
                db.execute("UPDATE jobs SET status='cancelled',speed_bps=0 WHERE id=? AND status='cancelling'", (job['id'],))

    def download(self, job):
        directory = self.store.root / 'downloads' / job['id']
        directory.mkdir(parents=True, exist_ok=True)
        logfile = directory / 'download.log'
        self.store.update(job['id'], stage='setup', stage_at=time.time())
        append_event(logfile, 'setup', f'Download started. Mode={job.get("mode", "auto")}; silence limit={self.idle_timeout:g}s; conversion silence limit=1800s; overall limit=7200s.')
        try:
            sources = [job['url'], *json.loads(job.get('backups') or '[]')][:3]
            remaining = job['download_deadline'] - time.time() if job.get('download_deadline') else 7200
            deadline = time.monotonic() + min(7200, remaining)
            selected = json.loads(job.get('retry_sources') or '[]') or list(range(len(sources)))
            retry_sources = []
            for index in selected:
                if time.monotonic() >= deadline:
                    raise RuntimeError('Download interrupted or exceeded two hours. Retry when ready.')
                url = sources[index]
                latest = self.store.get(job['id'])
                if not latest or latest['status'] in ('cancelled', 'cancelling') or self.stop.is_set():
                    if latest:
                        self.store.update(job['id'], status='cancelled')
                    return
                if not self.store.begin_source(job['id'], url):
                    return
                append_event(logfile, 'setup', f'Trying supplied source {index+1}/{len(sources)}: {url}')
                try:
                    # Separate attempts prevent native downloaders from resuming
                    # a different source's completed or partial media.
                    attempt_dir = directory / ('attempt-' + str(time.time_ns())) if len(sources) > 1 else directory
                    attempt_dir.mkdir(exist_ok=True)
                    self._download({**job, 'url': url, '_deadline': deadline}, attempt_dir)
                    break
                except Exception as exc:
                    if attempt_dir != directory:
                        shutil.rmtree(attempt_dir, ignore_errors=True)
                    latest = self.store.get(job['id'])
                    append_event(logfile, latest['stage'] if latest else 'setup', f'Source {index+1} failed: {exc}')
                    if self.stop.is_set() or not latest or latest['status'] in ('cancelled','cancelling') or any(
                            word in str(exc).lower() for word in ('ffmpeg is missing', 'free storage', 'no space', 'exceeded two hours')):
                        raise
                    if latest['status'] == 'downloading' and temporary_failure(exc):
                        retry_sources.append(index)
                    if index == selected[-1]:
                        if retry_sources:
                            raise TemporaryDownloadError(exc, retry_sources) from exc
                        raise
        except Exception as exc:
            latest = self.store.get(job['id'])
            if latest:
                append_event(logfile, latest['stage'], str(exc), outcome='failed')
            raise
        else:
            latest = self.store.get(job['id'])
            if not latest:
                return
            if latest['status'] == 'complete':
                self.store.update(job['id'], stage='complete', stage_at=time.time())
            append_event(logfile, latest['stage'], f'Download ended: {latest["status"]}.')

    def _download(self, job, directory):
        if not shutil.which('ffmpeg'):
            raise RuntimeError('FFmpeg is missing. Run pkg install ffmpeg in Termux.')
        if shutil.disk_usage(directory).free < 256 * 1024**2:
            raise RuntimeError('Less than 256 MB free. Free storage before retrying.')

        logfile = self.store.root / 'downloads' / job['id'] / 'download.log'
        attempts = [None, 'syndication'] if is_x_url(job['url']) and job.get('mode') != 'browser' else [None]
        can_browse = job.get('mode') != 'browser' and social_host(urlsplit(job['url']).hostname or '')
        last_error = None

        for attempt_index, fallback in enumerate(attempts):
            result = None
            tail = ''
            terminal_error = None
            started = time.monotonic()
            last_output = started
            stage = 'browser_start' if fallback == 'browser' or job.get('mode') == 'browser' else 'extract'
            self.store.update(job['id'], stage=stage, stage_at=time.time(), speed_bps=0)
            process = None
            def consume(line):
                nonlocal tail, result, last_output, stage, terminal_error
                last_output = time.monotonic()
                tail = (tail + line)[-3000:]
                if line.startswith(('BROWSING:', 'Traceback (most recent call last):')):
                    terminal_error = None
                if re.match(r'^(?:ERROR|[\w.]*Error|[\w.]*Exception):', line):
                    terminal_error = line.strip()[:1200]
                next_stage = None
                try:
                    if line.startswith('DIAG:'):
                        data = json.loads(line[5:])
                        if isinstance(data, dict) and data.get('stage') in STAGES:
                            next_stage = data['stage']
                    elif line.startswith('PROGRESS:'):
                        percent, _, raw_speed = line[9:].strip().partition('|')
                        speed = 0
                        try:
                            speed = float(raw_speed)
                        except ValueError:
                            pass
                        fields = {'speed_bps': speed if speed > 0 and math.isfinite(speed) else 0}
                        if percent.strip() not in ('', 'NA', 'N/A', 'Unknown', 'Unknown%'):
                            fields['progress'] = min(99, max(0, float(percent.strip().strip('%'))))
                        self.store.update(job['id'], **fields)
                        next_stage = 'download'
                    elif line.startswith('RECORDING:'):
                        self.store.update(job['id'], progress=-2)
                        next_stage = 'record'
                    elif line.startswith('BROWSING:'):
                        self.store.update(job['id'], progress=-1)
                        next_stage = 'browser_start'
                    elif line.startswith('TITLE:'):
                        self.store.update(job['id'], title=str(json.loads(line[6:])))
                    elif line.startswith('RESULT:'):
                        result = json.loads(line[7:])
                    elif line.startswith('PROCESSING:') or '[ExtractAudio]' in line or '[Merger]' in line:
                        next_stage = 'convert'
                        with self.store.connect() as db:
                            db.execute("UPDATE jobs SET status='processing',speed_bps=0 WHERE id=? AND status='downloading'", (job['id'],))
                except (ValueError, TypeError):
                    pass
                if next_stage and next_stage != stage:
                    stage = next_stage
                    self.store.update(job['id'], stage=stage, stage_at=time.time())
            with logfile.open('a') as output, logfile.open() as reader:
                reader.seek(0, os.SEEK_END)
                output.write(f'\n=== extraction attempt {attempt_index + 1}/{len(attempts)} ({fallback or job.get("mode", "auto")}) ===\n')
                output.flush()
                download_command = command(job, directory, fallback) if fallback else command(job, directory)
                process = subprocess.Popen(download_command, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    while True:
                        for line in reader:
                            consume(line)
                        cancelled = self.store.get(job['id'])['status'] in ('cancelled', 'cancelling')
                        silence_limit = 1800 if stage == 'convert' else self.idle_timeout
                        silent = process.poll() is None and time.monotonic() - last_output > silence_limit
                        if cancelled or self.stop.is_set() or time.monotonic() > job.get('_deadline', started + 7200) or silent:
                            if process.poll() is None:
                                os.killpg(process.pid, signal.SIGTERM)
                                try:
                                    process.wait(timeout=5)
                                except subprocess.TimeoutExpired:
                                    os.killpg(process.pid, signal.SIGKILL)
                            if cancelled:
                                process.wait()
                                self.store.update(job['id'], status='cancelled')
                                return
                            if silent:
                                raise RuntimeError(f'No downloader output for {silence_limit:g} seconds during {STAGES[stage]}. The attempt was stopped. Open Diagnostics and save the log.')
                            raise RuntimeError('Download interrupted or exceeded two hours. Retry when ready.')
                        if process.poll() is not None:
                            remaining = reader.read()
                            for line in remaining.splitlines():
                                consume(line + '\n')
                            append_event(logfile, stage, f'Downloader exited with code {process.returncode} after {time.monotonic() - started:.1f}s.')
                            break
                        self.stop.wait(.4)

                    if process.returncode == 0 and result:
                        filename = result.get('filepath')
                        if not filename:
                            raise RuntimeError('Downloader returned no output path.')
                        path = (directory / filename).resolve()
                        if not path.is_relative_to(directory.resolve()) or not path.is_file():
                            raise RuntimeError('Output file is missing or outside its download folder.')
                        subtitles = subtitle_metadata(result)
                        with self.store.connect() as db:
                            db.execute("UPDATE jobs SET status='complete',progress=100,speed_bps=0,title=?,filename=?,subtitle_status=?,subtitle_languages=?,subtitle_count=? WHERE id=? AND status NOT IN ('cancelled','cancelling')",
                                       (result.get('title', path.stem), str(path.relative_to(self.store.root.resolve())),
                                        subtitles['subtitle_status'], json.dumps(subtitles['subtitle_languages']),
                                        subtitles['subtitle_count'], job['id']))
                            organize(db, job['id'])
                        if self.store.get(job['id'])['status'] == 'cancelling':
                            self.store.update(job['id'], status='cancelled')
                        return

                    last_error = terminal_error or tail[-1200:] or 'Download did not produce a file.'
                    can_browse = can_browse and fallback != 'browser' and social_source_missing(tail)
                    if attempt_index + 1 == len(attempts):
                        if can_browse:
                            attempts.append('browser')
                        else:
                            raise RuntimeError(last_error)
                finally:
                    if process and process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                    if process:
                        process.wait()

        raise RuntimeError(last_error or 'Download did not produce a file.')
