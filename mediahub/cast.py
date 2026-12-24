"""Prepare a single seekable MP4 for VLC renderers that drop between tracks."""
import json
import math
import re
import shutil
import subprocess
import threading
import uuid

from flask import abort, jsonify, request, send_file

from .vlc import ready_path

RESERVE = 256 * 1024**2
LIFETIME = 12 * 60 * 60
INCOMPATIBLE = 'These videos have different tracks or formats. Choose a shorter matching range or use the VLC playlist.'


class UnsupportedVideo(ValueError):
    """A safe, actionable compatibility explanation for the player UI."""


def clean_abandoned(root):
    # Called only after taking the service lock, following an unclean shutdown.
    for folder in root.glob('.mediahub-cast-*'):
        if re.fullmatch(r'\.mediahub-cast-[a-f0-9]{32}', folder.name) and not folder.is_symlink():
            shutil.rmtree(folder, ignore_errors=True)


def probe(path):
    result = subprocess.run([
        'ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-f', 'mov',
        '-show_entries', 'stream=codec_type,codec_name,width,height,pix_fmt,time_base,sample_rate,channels,channel_layout:stream_tags=language:format=duration',
        '-of', 'json', str(path)
    ], capture_output=True, check=True, timeout=20)
    info = json.loads(result.stdout)
    duration = float(info['format']['duration'])
    tracks = info['streams']
    if (not math.isfinite(duration) or duration <= 0 or
            sum(t['codec_type'] == 'video' for t in tracks) != 1 or
            any(t.get('codec_name') not in ('h264', 'aac', 'mov_text') for t in tracks)):
        raise UnsupportedVideo('Continuous playback needs H.264 MP4 video with AAC or no audio. Use the VLC playlist for these files.')
    return tracks, round(duration * 1000)


class Cast:
    """One temporary copy at a time, kept out of the download queue and Library."""
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.current = None
        self.process = None
        self.timer = None

    def status(self):
        with self.lock:
            if not self.current:
                return None
            result = dict(self.current)
            if result['state'] == 'preparing':
                try:
                    written = self.path.stat().st_size
                    result['progress'] = min(99, int(100 * written / result['bytes']))
                except OSError:
                    result['progress'] = 0
            return result

    def prepare(self, ident, ids):
        if not isinstance(ids, list) or not 2 <= len(ids) <= 500 or not all(isinstance(i, str) for i in ids):
            raise ValueError('Choose at least two consecutive saved videos.')
        with self.lock:
            if self.current:
                raise ValueError('Clear the previous continuous video before preparing another.')
            jobs = self.store.batch_jobs(ident)
            start = next((n for n, j in enumerate(jobs) if j['id'] == ids[0]), None)
            chosen = jobs[start:start + len(ids)] if start is not None else []
            if [j['id'] for j in chosen] != ids or any(j['kind'] != 'video' for j in chosen):
                raise ValueError('Select consecutive videos from one collection.')
            files = [ready_path(self.store, job) for job in chosen]
            if not all(files):
                raise ValueError('One of these videos is missing or unfinished. Check the collection again.')
            sizes = [path.stat().st_size for path in files]
            if not all(sizes):
                raise ValueError('One of the selected videos is empty.')
            size = sum(sizes)
            if shutil.disk_usage(self.store.root).free < size * 1.05 + RESERVE:
                raise ValueError('Not enough free space for a temporary copy. Choose fewer videos or use the VLC playlist.')
            key = uuid.uuid4().hex
            self.path = self.store.root / ('.mediahub-cast-' + key) / 'continuous.mp4'
            self.path.parent.mkdir(mode=0o700)
            self.ids = set(ids)
            self.current = dict(id=key, collection=ident, state='preparing', count=len(ids),
                                first=chosen[0]['episode_label'], last=chosen[-1]['episode_label'], bytes=size)
            threading.Thread(target=self.build, args=(key, self.path, files, chosen),
                             daemon=True, name='continuous-video').start()
            return self.status()

    def matches(self, key):
        return bool(self.current and self.current['id'] == key)

    def expire_after(self, key, seconds):
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(seconds, self.discard, args=(key,))
        self.timer.daemon = True
        self.timer.start()

    def discard(self, key):
        with self.lock:
            if not self.matches(key):
                return False
            if self.timer:
                self.timer.cancel()
            if self.process and self.process.poll() is None:
                self.process.kill()
            self.process = None
            self.current = None
            shutil.rmtree(self.path.parent, ignore_errors=True)
            return True

    def close(self):
        with self.lock:
            if self.current:
                self.discard(self.current['id'])

    def discard_if_overlap(self, ids):
        with self.lock:
            if self.current and not self.ids.isdisjoint(ids):
                self.discard(self.current['id'])

    def build(self, key, output, files, jobs):
        folder = output.parent
        error = 'Could not prepare this video. Check free space and FFmpeg, or use the VLC playlist.'
        try:
            elapsed = 0
            chapters = [';FFMETADATA1']
            manifest = ['ffconcat version 1.0']
            for index, (path, job) in enumerate(zip(files, jobs)):
                with self.lock:
                    if not self.matches(key):
                        return
                streams, duration = probe(path)
                if index == 0:
                    reference = streams
                elif streams != reference:
                    raise UnsupportedVideo(INCOMPATIBLE)
                # No imported paths, URLs or user titles in either FFmpeg script.
                alias = folder / f'part{index}.mp4'
                alias.symlink_to(path)
                manifest.append(f'file {alias.name}')
                chapters.extend(['[CHAPTER]', 'TIMEBASE=1/1000', f'START={elapsed}', f'END={elapsed + duration}',
                                 f'title=Item {job["position"]}'])
                elapsed += duration
            (folder / 'list.txt').write_text('\n'.join(manifest) + '\n')
            (folder / 'chapters.txt').write_text('\n'.join(chapters) + '\n')
            # Let the MP4 muxer correct overlapping AAC encoder delay at joins.
            args = ['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file',
                    '-f', 'concat', '-safe', '1', '-i', 'list.txt', '-f', 'ffmetadata', '-i', 'chapters.txt',
                    '-map', '0:v:0', '-map', '0:a?', '-map', '0:s?', '-map_chapters', '1', '-c', 'copy',
                    '-movflags', '+faststart', output.name]
            with self.lock:
                if not self.matches(key):
                    return
                proc = self.process = subprocess.Popen(args, cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                if proc.wait(timeout=1800):
                    raise OSError('Could not write temporary MP4')
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            # The concat demuxer can stop early on a missing input even with exit code zero.
            check = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                    '-of', 'csv=p=0', str(output)], capture_output=True, check=True, timeout=20)
            actual = float(check.stdout) * 1000
            if not math.isfinite(actual) or abs(actual - elapsed) > 500:
                raise UnsupportedVideo(INCOMPATIBLE)
            with self.lock:
                if self.matches(key):
                    self.process = None
                    self.current.update(state='ready', bytes=output.stat().st_size)
                    self.expire_after(key, LIFETIME + elapsed / 1000)
            return
        except UnsupportedVideo as exc:
            error = str(exc)
        except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, OverflowError):
            pass
        with self.lock:
            if self.matches(key):
                self.process = None
                self.current.update(state='failed', error=error)
                shutil.rmtree(folder, ignore_errors=True)
                self.expire_after(key, 600)


def install_cast(app, store):
    cast = app.extensions['cast'] = Cast(store)

    @app.post('/api/series/<ident>/continuous')
    def prepare_cast(ident):
        request.max_content_length = 32768
        body = request.get_json(silent=True)
        try:
            return jsonify(cast.prepare(ident, body.get('ids') if isinstance(body, dict) else None)), 202
        except ValueError as exc:
            return jsonify(error=str(exc)), 409
        except OSError:
            return jsonify(error='Check available files and storage, then try again.'), 409

    @app.delete('/api/continuous/<key>')
    def clear_cast(key):
        if not cast.discard(key):
            abort(404)
        return '', 204

    @app.get('/api/continuous/<key>.mp4')
    def continuous_file(key):
        with cast.lock:
            if not cast.matches(key) or cast.current['state'] != 'ready':
                abort(404)
            return send_file(cast.path, mimetype='video/mp4', conditional=True)

    return cast
