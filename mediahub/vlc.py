"""Local, seekable playback and ordered ready-episode playlists for VLC."""
import re
import secrets
from xml.etree import ElementTree as ET

from flask import abort, current_app, render_template, request, session, url_for
from .subtitle_status import subtitle_metadata


def ready_path(store, job):
    if not job or job['status'] != 'complete' or not job['filename']:
        return None
    if not re.fullmatch(r'[a-f0-9]{32}', job['id']):
        return None
    try:
        path = (store.root / job['filename']).resolve()
        directory = store.root / 'downloads' / job['id']
        if path.is_relative_to(directory) and path.is_file():
            return path
    except (OSError, RuntimeError):
        pass
    return None


def xml_text(value):
    # XML 1.0 excludes control characters, even when stored in a source title.
    return ''.join(c for c in value if c in '\t\n\r' or
                   '\u0020' <= c <= '\ud7ff' or '\ue000' <= c <= '\ufffd' or
                   '\U00010000' <= c <= '\U0010ffff')


def install_vlc(app, store):
    def series(ident):
        with store.connect() as db:
            group = db.execute('SELECT name FROM batches WHERE id=?', (ident,)).fetchone()
        if not group:
            abort(404)
        jobs = store.batch_jobs(ident)
        start = request.args.get('start')
        if start is None:
            return group['name'], jobs, [job for job in jobs if ready_path(store, job)]
        index = next((i for i, job in enumerate(jobs) if job['id'] == start), None)
        if index is None:
            abort(404)
        # A specific starting point should never jump over an unfinished item.
        playable = []
        for job in jobs[index:]:
            if not ready_path(store, job):
                break
            playable.append(job)
        return group['name'], jobs[index:], playable

    @app.get('/api/series/<ident>/playlist.xspf')
    def vlc_playlist(ident):
        title, _, jobs = series(ident)
        if not jobs:
            return 'No saved episodes are ready. Finish a download, then open the playlist again.', 409
        playlist = ET.Element('playlist', {'version': '1', 'xmlns': 'http://xspf.org/ns/0/'})
        ET.SubElement(playlist, 'title').text = xml_text(title)
        tracks = ET.SubElement(playlist, 'trackList')
        for job in jobs:
            track = ET.SubElement(tracks, 'track')
            ET.SubElement(track, 'location').text = url_for('file', ident=job['id'], play=1, _external=True)
            ET.SubElement(track, 'title').text = xml_text(job['episode_label'] or job['title'] or 'Episode')
        response = app.response_class(ET.tostring(playlist, encoding='utf-8', xml_declaration=True),
                                      mimetype='application/xspf+xml')
        disposition = 'attachment' if request.args.get('download') == '1' else 'inline'
        response.headers['Content-Disposition'] = f'{disposition}; filename="mediahub-{ident}.xspf"'
        return response

    @app.get('/vlc/<kind>/<ident>')
    def vlc_help(kind, ident):
        if not re.fullmatch(r'[a-f0-9]{32}', ident):
            abort(404)
        audio = False
        start = None
        collection = ''
        subtitles = subtitle_metadata({})
        if kind == 'jobs':
            job = store.get(ident)
            if not job:
                abort(404)
            title = job['title'] or job['episode_label'] or 'Your download'
            collection = job['batch_id']
            path = ready_path(store, job)
            ready, total = int(path is not None), 1
            audio = job['kind'] == 'audio'
            subtitles = subtitle_metadata(job)
            if ready and not audio:
                subtitles['cast_tracks'] = current_app.extensions['cast'].subtitle_tracks(path)
                if subtitles['cast_tracks']:
                    session.setdefault('csrf', secrets.token_hex(24))
            media_url = url_for('file', ident=ident, play=1, _external=True)
            save_url = url_for('file', ident=ident)
        elif kind == 'series':
            title, jobs, playable = series(ident)
            ready, total = len(playable), len(jobs)
            start = request.args.get('start')
            audio = bool(jobs and jobs[0]['kind'] == 'audio')
            collection = ident
            if start:
                title += ' · ' + jobs[0]['episode_label']
            media_url = url_for('vlc_playlist', ident=ident, start=start, _external=True)
            save_url = url_for('vlc_playlist', ident=ident, start=start, download=1)
        elif kind == 'continuous':
            cast = current_app.extensions['cast'].status()
            if not cast or cast['id'] != ident or not cast['playable']:
                abort(404)
            subtitles['preparing'] = cast['state'] == 'preparing'
            ready = total = cast['count']
            collection = cast['collection']
            title = (cast['title'] or cast['first'] or 'Video') if ready == 1 else cast['first'] + ' – ' + cast['last']
            subtitles['drawn'] = cast['track'] is not None
            media_url = url_for('continuous_file', key=ident, _external=True)
            save_url = None
        else:
            abort(404)
        return render_template('vlc.html', kind=kind, ident=ident, title=title, ready=ready,
                               total=total, audio=audio, start=start, collection=collection, media_url=media_url, save_url=save_url, **subtitles)
