"""Subtitle outcomes follow the completed file and cannot leak across retries."""
import sqlite3
import sys

import pytest

from mediahub.app import create_app
from mediahub.store import Store
from mediahub.worker import Worker


def subtitle_fields(job):
    return {key: job[key] for key in
            ('subtitle_status', 'subtitle_languages', 'subtitle_count')}


UNKNOWN = {'subtitle_status': 'unknown', 'subtitle_languages': [], 'subtitle_count': 0}
INCLUDED = {'subtitle_status': 'included', 'subtitle_languages': ['eng'], 'subtitle_count': 1}


def group_job(store):
    group = store.add_batch('Clips', [{'url': 'https://media.example.org/video',
                                     'label': 'One', 'backups': []}],
                            'video', '720', 'auto', 'subtitle-test-token')
    return group['id'], store.batch_jobs(group['id'])[0]


def seed_subtitle_outcome(store, ident, status='failed'):
    with store.connect() as db:
        db.execute("""UPDATE jobs SET status=?,subtitle_status='included',
            subtitle_languages='["eng"]',subtitle_count=1 WHERE id=?""", (status, ident))


def test_existing_database_migrates_subtitle_defaults(tmp_path):
    with sqlite3.connect(tmp_path / 'jobs.sqlite3') as db:
        db.execute('''CREATE TABLE jobs (
            id TEXT PRIMARY KEY, url TEXT NOT NULL, kind TEXT NOT NULL,
            quality TEXT NOT NULL, status TEXT NOT NULL, progress REAL DEFAULT 0,
            title TEXT DEFAULT '', filename TEXT DEFAULT '', error TEXT DEFAULT '',
            created REAL NOT NULL)''')
        db.execute("INSERT INTO jobs(id,url,kind,quality,status,created) VALUES ('old','x','video','720','complete',1)")
    store = Store(tmp_path)
    assert subtitle_fields(store.get('old')) == UNKNOWN
    assert subtitle_fields(store.add('y', 'audio', '192')) == UNKNOWN
    assert subtitle_fields(Store(tmp_path).get('old')) == UNKNOWN


def test_job_and_group_reads_decode_language_lists(tmp_path):
    store = Store(tmp_path)
    batch_id, job = group_job(store)
    seed_subtitle_outcome(store, job['id'], 'queued')
    for row in (store.get(job['id']), store.list()[0],
                store.batch_jobs(batch_id)[0], store.claim()):
        assert subtitle_fields(row) == INCLUDED
        assert isinstance(row['subtitle_languages'], list)


def test_job_and_group_api_expose_lists_not_database_json(tmp_path):
    app = create_app(tmp_path)
    store = app.extensions['store']
    batch_id, job = group_job(store)
    seed_subtitle_outcome(store, job['id'], 'complete')
    client = app.test_client()
    jobs = client.get('/api/jobs').get_json()['jobs']
    group = client.get(f'/api/series/{batch_id}/jobs').get_json()['jobs']
    assert subtitle_fields(jobs[0]) == INCLUDED
    assert subtitle_fields(group[0]) == INCLUDED


def test_corrupt_stored_language_json_does_not_break_history(tmp_path):
    store = Store(tmp_path)
    batch_id, job = group_job(store)
    with store.connect() as db:
        db.execute("UPDATE jobs SET subtitle_languages=? WHERE id=?", ('{broken json', job['id']))
    for row in (store.get(job['id']), store.list()[0], store.batch_jobs(batch_id)[0]):
        assert row['subtitle_languages'] == []


@pytest.mark.parametrize('action', ['begin_source', 'change_source', 'group_retry'])
def test_reused_job_clears_subtitles_before_new_attempt(tmp_path, action):
    store = Store(tmp_path)
    batch_id, job = group_job(store)
    seed_subtitle_outcome(store, job['id'], 'queued' if action == 'begin_source' else 'failed')
    if action == 'begin_source':
        assert store.begin_source(job['id'], 'https://backup.example.org/video')
    elif action == 'change_source':
        store.change_source(job['id'], 'https://backup.example.org/video', [], 'auto')
    else:
        assert store.batch_action(batch_id, 'retry')['retried'] == 1
    assert subtitle_fields(store.get(job['id'])) == UNKNOWN


def fake_downloader(monkeypatch, metadata, *, exit_code=0, cancel_store=None):
    def command(job, directory, fallback=None):
        output = directory / 'clip.mp4'
        result = {'title': 'Clip', 'filepath': str(output), **metadata}
        script = (
            'from pathlib import Path; import json; '
            f'Path({str(output)!r}).write_bytes(b"test media"); '
            'print("WARNING: Optional subtitle track could not be downloaded"); '
            f'print("RESULT:" + json.dumps({result!r}), flush=True); '
        )
        if cancel_store:
            script += (
                'import sqlite3; '
                f'db=sqlite3.connect({str(cancel_store.path)!r}); '
                f'db.execute("UPDATE jobs SET status=\'cancelling\' WHERE id=?", ({job["id"]!r},)); '
                'db.commit(); db.close(); '
            )
        if exit_code:
            script += 'print("ERROR: Actual media transfer failed", flush=True); '
        script += f'raise SystemExit({exit_code})'
        return [sys.executable, '-c', script]
    monkeypatch.setattr('mediahub.worker.command', command)
    monkeypatch.setattr('mediahub.worker.shutil.which', lambda _: '/fake/ffmpeg')


@pytest.mark.parametrize('metadata,expected', [(INCLUDED, INCLUDED), ({}, UNKNOWN),
    ({'subtitle_status': 'unavailable', 'subtitle_count': 0, 'subtitle_languages': []},
     {'subtitle_status': 'unavailable', 'subtitle_count': 0, 'subtitle_languages': []})])
def test_optional_subtitle_failure_preserves_completed_video(tmp_path, monkeypatch, metadata, expected):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    store.claim()
    fake_downloader(monkeypatch, metadata)
    Worker(store).download(job)
    saved = store.get(job['id'])
    assert saved['status'] == 'complete'
    assert (store.root / saved['filename']).read_bytes() == b'test media'
    assert subtitle_fields(saved) == expected


@pytest.mark.parametrize('metadata,expected', [
    ({**INCLUDED, 'subtitle_status': {'unexpected': 'object'}}, UNKNOWN),
    ({**INCLUDED, 'subtitle_status': ['included']}, UNKNOWN),
    ({**INCLUDED, 'subtitle_count': True},
     {'subtitle_status': 'unavailable', 'subtitle_languages': [], 'subtitle_count': 0}),
    ({**INCLUDED, 'subtitle_count': 999},
     {'subtitle_status': 'unavailable', 'subtitle_languages': [], 'subtitle_count': 0}),
    ({**INCLUDED, 'subtitle_count': 2,
      'subtitle_languages': ['ENG', 'en-US', 'eng', 'https://media.example.org/private?key=secret',
                             '../private.vtt', '<script>', {'lang': 'eng'}, None]},
     {'subtitle_status': 'included', 'subtitle_languages': ['eng', 'en-us'], 'subtitle_count': 2}),
])
def test_malformed_result_subtitles_do_not_fail_video_or_publish_unsafe_labels(
        tmp_path, monkeypatch, metadata, expected):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    store.claim()
    fake_downloader(monkeypatch, metadata)
    Worker(store).download(job)
    saved = store.get(job['id'])
    assert saved['status'] == 'complete'
    assert subtitle_fields(saved) == expected


def test_subtitle_result_does_not_hide_failed_media_process(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    store.claim()
    fake_downloader(monkeypatch, INCLUDED, exit_code=1)
    with pytest.raises(RuntimeError, match='Actual media transfer failed'):
        Worker(store).download(job)
    saved = store.get(job['id'])
    assert saved['status'] != 'complete'
    assert saved['filename'] == ''
    assert subtitle_fields(saved) == UNKNOWN


def test_cancelled_result_does_not_publish_subtitle_success(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/video', 'video', '720')
    store.claim()
    fake_downloader(monkeypatch, INCLUDED, cancel_store=store)
    Worker(store).download(job)
    saved = store.get(job['id'])
    assert saved['status'] == 'cancelled'
    assert saved['filename'] == ''
    assert subtitle_fields(saved) == UNKNOWN
