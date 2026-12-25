import json
import sys
import threading
import time

import pytest

from mediahub import anime_search
from mediahub.transfer_policy import DOWNLOAD_DELAYS, temporary_failure
from mediahub.store import Store
from mediahub.worker import Worker
from test_anime import finish, provider
from test_series import client, create, entry


def until(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(.01)


@pytest.mark.parametrize('reason', [
    'HTTP 429 Too Many Requests', 'HTTP Error 403: Forbidden', 'HTTP 404',
    'Search requires browser verification or account access.',
    'ERROR: Unsupported URL: https://demo.org/timeout', 'No space left on device',
    'Browser playback needs Chromium and ChromeDriver.', 'This video uses DRM.',
    'HTTP 401 after connection reset', 'Download interrupted or exceeded two hours.',
])
def test_permanent_errors_do_not_trigger_retry(reason):
    assert not temporary_failure(RuntimeError(reason))


@pytest.mark.parametrize('recovers', [True, False])
def test_only_the_failed_source_retries_three_times(tmp_path, monkeypatch, recovers):
    monkeypatch.setattr(anime_search, 'SEARCH_DELAYS', (.01, .01, .01))
    attempts = []
    def runner(source, query, root, cancelled):
        name = source['id']
        attempts.append(name)
        if name == 'limited':
            raise ValueError('HTTP 429')
        if name == 'empty':
            return {'results': []}
        if name == 'slow' and (attempts.count(name) < 4 or not recovers):
            raise ValueError('Could not read the search page after three attempts.')
        return {'results':[dict(title=name, url=f'https://{name}.example.org/detail/item')]}
    manager = anime_search.SearchManager(tmp_path, runner)
    job = manager.start('Demo', [provider(i) for i in ['ok', 'slow', 'empty', 'limited']])
    final = finish(manager, job['id'])
    assert [s['status'] for s in final['sources']] == ['ok', 'ok' if recovers else 'error', 'empty', 'error']
    assert final['sources'][1]['retries'] == 3
    assert len(final['groups']) == (2 if recovers else 1)
    assert sorted(attempts) == ['empty', 'limited', 'ok', 'slow', 'slow', 'slow', 'slow']


def test_stop_search_interrupts_backoff(tmp_path, monkeypatch):
    monkeypatch.setattr(anime_search, 'SEARCH_DELAYS', (60, 60, 60))
    calls = []
    def runner(*args):
        calls.append(1)
        raise RuntimeError('javascript error')
    manager = anime_search.SearchManager(tmp_path, runner)
    ident = manager.start('Fullmetal alchemist', [provider()])['id']
    until(lambda: manager.get(ident)['sources'][0]['status'] == 'retrying')
    assert manager.cancel(ident)
    assert finish(manager, ident)['sources'][0]['status'] == 'cancelled'
    assert calls == [1] and not manager.cache


def make_due(store):
    with store.connect() as db:
        db.execute("UPDATE jobs SET retry_at=1 WHERE status='queued' AND retry_count>0")


def test_download_retry_limit_keeps_position_and_deadline(client, monkeypatch):
    http, headers, store = client
    batch, _ = create(client, count=1)
    worker = Worker(store)
    calls = []
    def fail(job, directory):
        calls.append(job['id'])
        raise RuntimeError('ERROR: HTTP Error 503: Service Unavailable')
    monkeypatch.setattr(worker, '_download', fail)
    for attempt in range(4):
        job = store.claim()
        if not attempt:
            deadline = job['download_deadline']
        assert job['download_deadline'] == deadline
        worker.process(job)
        row, = store.batch_jobs(batch)
        assert row['id'] == job['id'] and row['position'] == 1
        if attempt < 3:
            assert row['status'] == 'queued' and row['retry_count'] == attempt+1
            assert row['retry_at']-row['stage_at'] == DOWNLOAD_DELAYS[attempt]
            assert store.claim() is None
            make_due(store)
    assert len(calls) == 4 and len(set(calls)) == 1
    assert row['status'] == 'failed' and row['retry_count'] == 3 and row['retry_at'] == 0
    assert http.post(f'/api/series/{batch}/retry', headers=headers).json['retried'] == 1
    row, = store.batch_jobs(batch)
    assert row['retry_count'] == row['retry_at'] == row['download_deadline'] == 0


def test_retry_survives_restart_pause_and_skips_refused_backup(client, monkeypatch):
    http, headers, store = client
    batch, _ = create(client, entries=[entry(1, backups=['https://other.example.org/1']), entry(2)])
    calls = []
    def run(job, directory):
        calls.append(job['url'])
        if len(calls) == 1:
            raise RuntimeError('ERROR: Connection reset by peer')
        if len(calls) == 2:
            raise RuntimeError('ERROR: HTTP Error 403: Forbidden')
        store.update(job['id'], status='complete')
    monkeypatch.setattr(Worker, '_download', lambda self, job, directory: run(job, directory))
    first = store.claim()
    Worker(store).process(first)
    # Waiting retries do not block later episodes or consume a worker.
    second = store.claim()
    assert second['position'] == 2
    store.update(second['id'], status='complete')
    reopened = Store(store.root)
    reopened.recover()
    assert reopened.get(first['id'])['retry_count'] == 1
    reopened.batch_action(batch, 'pause')
    make_due(reopened)
    assert reopened.claim() is None
    reopened.batch_action(batch, 'resume')
    Worker(reopened).process(reopened.claim())
    assert calls == [first['url'], 'https://other.example.org/1', first['url']]
    assert [j['status'] for j in reopened.batch_jobs(batch)] == ['complete', 'complete']


def test_cancel_a_scheduled_retry_and_reset_on_change_of_source(client):
    http, headers, store = client
    batch, _ = create(client, count=1)
    job = store.claim()
    store.fail_attempt(job['id'], 'temporary', [0])
    http.post('/api/jobs/'+job['id']+'/cancel', headers=headers)
    make_due(store)
    assert store.claim() is None and store.get(job['id'])['status'] == 'cancelled'
    store.change_source(job['id'], 'https://other.example.org/1', [], 'browser')
    assert store.claim()['retry_count'] == 0
    store.batch_action(batch, 'cancel')
    assert store.fail_attempt(job['id'], 'temporary', [0]) is None
    assert store.get(job['id'])['status'] == 'cancelled'


def test_retry_does_not_extend_time_budget(tmp_path):
    store = Store(tmp_path)
    store.add('https://example.org/show', 'video', '720')
    job = store.claim()
    with store.connect() as db:
        db.execute('UPDATE jobs SET download_deadline=?', (time.time() + 1,))
    assert store.fail_attempt(job['id'], 'timeout', [0]) is None
    assert store.get(job['id'])['status'] == 'failed'


def test_worker_retries_real_child_in_place(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.add('https://media.example.org/show', 'video', '720')
    worker = Worker(store)
    def command(current, directory):
        if not current['retry_count']:
            return [sys.executable, '-c', "raise SystemExit('ERROR: The connection timed out')"]
        path = directory / 'complete.mp4'
        return [sys.executable, '-c',
                f"from pathlib import Path;Path({str(path)!r}).write_bytes(b'output');"
                f"print('RESULT:'+{json.dumps({'filepath':str(path)})!r})"]
    monkeypatch.setattr('mediahub.worker.command', command)
    worker.process(store.claim())
    make_due(store)
    worker.process(store.claim())
    assert store.get(job['id'])['status'] == 'complete'
    assert store.summary()['counts'] == {'complete':1}
    assert 'Automatic retry 1 of 3' in (tmp_path / 'downloads' / job['id'] / 'download.log').read_text()
