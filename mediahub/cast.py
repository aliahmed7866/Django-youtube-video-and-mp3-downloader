"""Prepare a temporary MP4 for VLC and stream captioned video as it is encoded."""
import json
import math
import re
import shutil
import subprocess
import threading
import time
import uuid

from flask import abort, jsonify, request, send_file

from .vlc import ready_path

RESERVE = 256 * 1024**2
LIFETIME = 12 * 60 * 60
INCOMPATIBLE = 'These videos have different tracks or formats. Choose a shorter matching range or use the VLC playlist.'
NO_TRACK = 'This subtitle track is missing or empty. Check the saved video in Library and try Download again.'
MAX_CAPTIONS = 16 * 1024**2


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


def has_start_buffer(path):
    """Wait for three complete media fragments, not just an MP4 header."""
    try:
        with path.open('rb') as video:
            end = video.seek(0, 2)
            offset = fragments = 0
            # Our FFmpeg output starts with ftyp, moov, then moof/mdat pairs.
            # Only inspect box headers, even for large videos.
            for _ in range(16):
                if offset + 8 > end:
                    break
                video.seek(offset)
                header = video.read(8)
                size = int.from_bytes(header[:4], 'big')
                if size < 8 or offset + size > end:
                    break
                offset += size
                if header[4:] == b'mdat':
                    fragments += 1
                    if fragments == 3:
                        return True
    except OSError:
        pass
    return False


class Cast:
    """One temporary copy at a time, kept out of the download queue and Library."""
    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.current = None
        self.process = None
        self.timer = None

    @staticmethod
    def subtitle_tracks(path):
        """Read the actual MP4 on the VLC help page, including older, unindexed downloads."""
        try:
            streams, _ = probe(path)
            return [s.get('tags', {}).get('language') or 'und' for s in streams
                    if s['codec_type'] == 'subtitle'][:8]
        except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, OverflowError):
            return None

    def status(self):
        with self.lock:
            if not self.current:
                return None
            result = dict(self.current)
            result['playable'] = result['state'] == 'ready'
            if result['state'] == 'preparing':
                try:
                    if result['track'] is not None:
                        result['playable'] = has_start_buffer(self.path)
                        # Re-encoded size varies. Measure the timestamp instead.
                        with self.path.with_name('progress.txt').open('rb') as progress:
                            progress.seek(max(0, progress.seek(0, 2) - 2048))
                            times = re.findall(rb'out_time_us=(\d+)\n', progress.read())
                        percent = 100 * int(times[-1]) / self.duration_us if times else 0
                    else:
                        percent = 100 * self.path.stat().st_size / result['bytes']
                    result['progress'] = min(99, int(percent))
                except OSError:
                    result['progress'] = 0
            return result

    def stream(self, key, path):
        """Follow this copy from byte zero, without holding the lock while waiting or sending."""
        try:
            with path.open('rb') as video:
                while True:
                    with self.lock:
                        if not self.matches(key) or self.current['state'] == 'failed':
                            return
                        finished = self.current['state'] == 'ready'
                    chunk = video.read(128 * 1024)
                    if chunk:
                        yield chunk
                    elif finished:
                        return
                    else:
                        # A temporary EOF between fragments is not the end of playback.
                        time.sleep(.15)
        except FileNotFoundError:
            return  # Cleared between opening the URL and the first read.

    def prepare(self, ident, ids, track=None, *, single=False):
        if (single or track is not None) and (type(track) is not int or not 0 <= track < 8):
            raise ValueError('Choose a saved subtitle track.')
        if not single and (not isinstance(ids, list) or not 2 <= len(ids) <= 500 or not all(isinstance(i, str) for i in ids)):
            raise ValueError('Choose at least two consecutive saved videos.')
        with self.lock:
            if self.current:
                raise ValueError('Clear the previous temporary video in Library before preparing another.')
            if single:
                job = self.store.get(ident)
                if not job or job['kind'] != 'video':
                    raise ValueError('Choose a saved video in Library.')
                ids, chosen = [ident], [job]
            else:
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
            self.current = dict(id=key, collection=chosen[0]['batch_id'], state='preparing', count=len(ids),
                                track=track, title=chosen[0]['title'] if single else '',
                                first=chosen[0]['episode_label'], last=chosen[-1]['episode_label'], bytes=size)
            threading.Thread(target=self.build, args=(key, self.path, files, chosen, track),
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

    def run_ffmpeg(self, key, folder, args, timeout):
        with self.lock:
            if not self.matches(key):
                raise OSError('Cancelled')
            proc = self.process = subprocess.Popen(args, cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            if proc.wait(timeout=timeout):
                raise OSError('Could not prepare temporary video')
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def extract_captions(self, key, captions, parts, track):
        # The concat demuxer reads the entire collection even for a subtitle-only
        # map. Open each indexed MP4 directly so it can seek to the text packets.
        # Use the same offsets as the chapter and video timelines.
        deadline = time.monotonic() + 600
        temp = captions.with_name('part.srt')
        with captions.open('wb') as combined:
            for name, start_ms in parts:
                remaining = MAX_CAPTIONS - combined.tell()
                args = ['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file',
                        '-f', 'mov', '-i', name, '-map', f'0:s:{track}',
                        '-output_ts_offset', f'{start_ms / 1000:.3f}', '-fs', str(remaining),
                        '-f', 'srt', temp.name]
                self.run_ffmpeg(key, captions.parent, args, deadline - time.monotonic())
                if temp.stat().st_size >= remaining:
                    raise UnsupportedVideo('The subtitle file is too large. Choose fewer videos.')
                with temp.open('rb') as cues:
                    if b'-->' not in cues.peek(256):
                        raise UnsupportedVideo(NO_TRACK)
                    shutil.copyfileobj(cues, combined)
                temp.unlink()

    def build(self, key, output, files, jobs, track):
        folder = output.parent
        error = 'Could not prepare this video. Check free space and FFmpeg, or use the VLC playlist.'
        if track is not None:
            error = 'Could not draw subtitles. Check free space and FFmpeg subtitle support. Your saved video is unchanged.'
        try:
            elapsed = 0
            chapters = [';FFMETADATA1']
            manifest = ['ffconcat version 1.0']
            parts = []
            for index, (path, job) in enumerate(zip(files, jobs)):
                with self.lock:
                    if not self.matches(key):
                        return
                streams, duration = probe(path)
                if track is not None and track >= sum(s['codec_type'] == 'subtitle' for s in streams):
                    raise UnsupportedVideo(NO_TRACK)
                if index == 0:
                    reference = streams
                elif streams != reference:
                    raise UnsupportedVideo(INCOMPATIBLE)
                # No imported paths, URLs or user titles in either FFmpeg script.
                alias = folder / f'part{index}.mp4'
                alias.symlink_to(path)
                manifest.append(f'file {alias.name}')
                if track is not None:
                    manifest.append(f'duration {duration / 1000:.3f}')
                    parts.append((alias.name, elapsed))
                chapters.extend(['[CHAPTER]', 'TIMEBASE=1/1000', f'START={elapsed}', f'END={elapsed + duration}',
                                 f'title=Item {job["position"]}'])
                elapsed += duration
            (folder / 'list.txt').write_text('\n'.join(manifest) + '\n')
            (folder / 'chapters.txt').write_text('\n'.join(chapters) + '\n')
            source = ['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file',
                      '-f', 'concat', '-safe', '1', '-i', 'list.txt']
            args = [*source, '-f', 'ffmetadata', '-i', 'chapters.txt', '-map', '0:v:0', '-map', '0:a?',
                    '-map_chapters', '1']
            timeout = 1800
            if track is None:
                args += ['-map', '0:s?', '-c', 'copy', '-movflags', '+faststart']
            else:
                captions = folder / 'captions.srt'
                self.extract_captions(key, captions, parts, track)
                with self.lock:
                    if not self.matches(key):
                        return
                    self.duration_us = max(1, elapsed) * 1000
                budget = shutil.disk_usage(folder).free - RESERVE
                if budget < 1:
                    raise UnsupportedVideo('Free some storage before preparing a temporary video.')
                # Append self-contained fragments to the same copy VLC will
                # seek in later. Never move or rewrite bytes already sent.
                args += ['-vf', 'subtitles=captions.srt', '-c:v', 'libx264', '-preset', 'veryfast',
                         '-crf', '21', '-threads:v', '2', '-pix_fmt', 'yuv420p', '-c:a', 'copy',
                         '-force_key_frames', 'expr:gte(t,n_forced*2)', '-flush_packets', '1',
                         '-movflags', '+frag_keyframe+delay_moov+default_base_moof',
                         '-progress', 'progress.txt', '-fs', str(budget)]
                timeout = min(12 * 3600, max(1800, 5 * elapsed / 1000))
            self.run_ffmpeg(key, folder, [*args, output.name], timeout)
            if track is not None:
                captions.unlink()
            # The concat demuxer can stop early on a missing input even with exit code zero.
            # Chapter metadata can cover the whole programme even if an
            # output size limit cut the video stream short.
            check = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                    '-show_entries', 'stream=duration' if track is not None else 'format=duration',
                                    '-of', 'csv=p=0', str(output)], capture_output=True, check=True, timeout=20)
            actual = float(check.stdout) * 1000
            if not math.isfinite(actual) or abs(actual - elapsed) > 500:
                if track is not None:
                    raise UnsupportedVideo('The copy ended early. Check free space or choose fewer videos.')
                raise UnsupportedVideo(INCOMPATIBLE)
            with self.lock:
                if self.matches(key):
                    (folder / 'progress.txt').unlink(missing_ok=True)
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
    # Leave Waitress workers available for the UI and cancellation.
    stream_slots = threading.BoundedSemaphore(2)

    @app.post('/api/jobs/<ident>/cast', defaults={'single': True})
    @app.post('/api/series/<ident>/continuous', defaults={'single': False})
    def prepare_cast(ident, single):
        request.max_content_length = 32768
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error='Choose a video and subtitle track.'), 400
        try:
            return jsonify(cast.prepare(ident, body.get('ids'), body.get('track'), single=single)), 202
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
            if not cast.matches(key):
                abort(404)
            if cast.current['state'] == 'ready':
                return send_file(cast.path, mimetype='video/mp4', conditional=True)
            if not cast.status()['playable']:
                abort(404)
            # VLC requests bytes=0- on its first connection. Until the file
            # is complete, send a sequential response with no snapshot length.
            response = app.response_class(cast.stream(key, cast.path), mimetype='video/mp4',
                                          headers={'Accept-Ranges': 'none'})
            if request.method != 'HEAD':
                if not stream_slots.acquire(blocking=False):
                    abort(503)
                response.call_on_close(stream_slots.release)
            return response

    return cast
