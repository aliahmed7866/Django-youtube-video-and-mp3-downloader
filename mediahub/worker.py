import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from .links import social_host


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
            '--progress-template', 'download:PROGRESS:%(progress._percent_str)s',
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
    lower = message.lower()
    if 'browser playback needs chromium' in lower:
        return 'Enable browser playback in Termux, then retry this player. See Browser playback below.'
    if 'browser found no reusable video' in lower:
        return 'This player offers no reusable file. For public playback, you can import an Android screen recording.'
    if 'browser playback could not start' in lower or 'session not created' in lower or 'browser playback timed out' in lower:
        return 'Browser playback could not finish. Check the Chromium setup under Browser playback, then retry.'
    if 'public internet' in lower:
        return 'This link points to a local or private network. Use a public video page.'
    if 'drm' in lower:
        return 'This video uses DRM. Media Hub can save unprotected public video.'
    if re.search(r'\bhttp(?: error)? (?:401|402|403)\b', lower) or any(
            word in lower for word in ('login required', 'requires login', 'private video', 'sign in', 'log in', 'login_required',
                                      'members only', 'members-only', 'subscriber', 'subscription', 'premium',
                                      'paywall', 'password')):
        return 'This site requires account verification, payment or permission, or blocks public downloads.'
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


class Worker:
    def __init__(self, store):
        self.store = store
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True, name='downloads')

    def start(self):
        self.store.recover()
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            job = self.store.claim()
            if not job:
                self.stop.wait(1)
                continue
            try:
                self.download(job)
            except Exception as exc:
                if self.store.get(job['id'])['status'] in ('cancelled', 'cancelling'):
                    self.store.update(job['id'], status='cancelled')
                else:
                    self.store.update(job['id'], status='failed', error=friendly_error(str(exc)))

    def download(self, job):
        if not shutil.which('ffmpeg'):
            raise RuntimeError('FFmpeg is missing. Run pkg install ffmpeg in Termux.')
        directory = self.store.root / 'downloads' / job['id']
        directory.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(directory).free < 256 * 1024**2:
            raise RuntimeError('Less than 256 MB free. Free storage before retrying.')

        logfile = directory / 'download.log'
        attempts = [None, 'syndication'] if is_x_url(job['url']) and job.get('mode') != 'browser' else [None]
        can_browse = job.get('mode') != 'browser' and social_host(urlsplit(job['url']).hostname or '')
        last_error = None

        for attempt_index, fallback in enumerate(attempts):
            result = None
            tail = ''
            started = time.monotonic()
            process = None
            with logfile.open('a') as output, logfile.open() as reader:
                reader.seek(0, os.SEEK_END)
                output.write(f'\n=== extraction attempt {attempt_index + 1}/{len(attempts)} ({fallback or "public"}) ===\n')
                output.flush()
                download_command = command(job, directory, fallback) if fallback else command(job, directory)
                process = subprocess.Popen(download_command, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
                try:
                    while True:
                        for line in reader:
                            tail = (tail + line)[-3000:]
                            if line.startswith('PROGRESS:'):
                                try:
                                    progress = min(99, max(0, float(line.split(':', 1)[1].strip().strip('%'))))
                                    self.store.update(job['id'], progress=progress)
                                except ValueError:
                                    pass
                            elif line.startswith('RECORDING:'):
                                self.store.update(job['id'], progress=-2)
                            elif line.startswith('BROWSING:'):
                                self.store.update(job['id'], progress=-1)
                            elif line.startswith('TITLE:'):
                                self.store.update(job['id'], title=str(json.loads(line[6:])))
                            elif line.startswith('RESULT:'):
                                result = json.loads(line[7:])
                            elif line.startswith('PROCESSING:') or '[ExtractAudio]' in line or '[Merger]' in line:
                                if self.store.get(job['id'])['status'] not in ('cancelled', 'cancelling'):
                                    self.store.update(job['id'], status='processing')
                        cancelled = self.store.get(job['id'])['status'] in ('cancelled', 'cancelling')
                        if cancelled or self.stop.is_set() or time.monotonic() - started > 7200:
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
                            raise RuntimeError('Download interrupted or exceeded two hours. Retry when ready.')
                        if process.poll() is not None:
                            remaining = reader.read()
                            tail = (tail + remaining)[-3000:]
                            for line in remaining.splitlines():
                                if line.startswith('RESULT:'):
                                    result = json.loads(line[7:])
                            break
                        self.stop.wait(.4)

                    if process.returncode == 0 and result:
                        filename = result.get('filepath')
                        if not filename:
                            raise RuntimeError('Downloader returned no output path.')
                        path = (directory / filename).resolve()
                        if not path.is_relative_to(directory.resolve()) or not path.is_file():
                            raise RuntimeError('Output file is missing or outside its download folder.')
                        with self.store.connect() as db:
                            db.execute("UPDATE jobs SET status='complete',progress=100,title=?,filename=? WHERE id=? AND status NOT IN ('cancelled','cancelling')",
                                       (result.get('title', path.stem), str(path.relative_to(self.store.root.resolve())), job['id']))
                        if self.store.get(job['id'])['status'] == 'cancelling':
                            self.store.update(job['id'], status='cancelled')
                        return

                    last_error = tail[-1200:] or 'Download did not produce a file.'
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
