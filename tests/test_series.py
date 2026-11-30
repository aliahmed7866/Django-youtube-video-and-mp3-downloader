import concurrent.futures
import io
import json
from pathlib import Path
import sys
import threading
import zipfile

import pytest

from mediahub.app import create_app, media_url
from mediahub.series import entries_from
from mediahub.store import Store
from mediahub.worker import Worker


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    client.get('/')
    with client.session_transaction() as session:
        headers = {'X-CSRF-Token':session['csrf']}
    return client, headers, app.extensions['store']


def entry(number, **values):
    return {'url':f'https://media.example.org/ep-{number}', 'label':f'Episode {number}', 'backups':[], **values}


def create(client, count=3, entries=None):
    http, headers, store = client
    entries = entries or [entry(number) for number in range(1,count+1)]
    preview = http.post('/api/series/preview',json={'entries':entries},headers=headers)
    assert preview.status_code == 200, preview.json
    body = {'entries':preview.json['entries'], 'token':preview.json['token'], 'name':'Demo Season 1 · Sub'}
    response = http.post('/api/series',json=body,headers=headers)
    assert response.status_code == 201, response.json
    return response.json['id'], body


def test_bulk_preview_validation_dedup_and_no_queue_side_effect(client):
    http, headers, store = client
    text = 'Ep 1 | https://one.example.org/watch/1 | https://two.example.org/watch/1\nhttps://one.example.org/watch/1\nhttps://one.example.org/watch/2'
    preview = http.post('/api/series/preview',json={'text':text},headers=headers)
    assert preview.status_code == 200
    assert len(preview.json['entries']) == 2
    assert preview.json['entries'][0]['backups'] == ['https://two.example.org/watch/1']
    assert store.summary()['total'] == 0
    for value in ([entry(1),entry(2,url='http://127.0.0.1/')], [entry(1,backups=['file:///tmp/a'])],
                  [entry(1,backups=['https://x.example.org']*3)], [entry(1,label=[])], [], 'not a link'):
        assert http.post('/api/series/preview',json={'entries':value},headers=headers).status_code == 400
    assert http.post('/api/series/preview',json={'entries':[entry(1)]}).status_code == 403


def test_series_queues_more_than_twenty_and_claims_episode_order(client):
    http, headers, store = client
    ident, body = create(client, count=120)
    assert store.summary()['counts']['queued'] == 120
    claimed = [store.claim() for _ in range(120)]
    assert [job['position'] for job in claimed] == list(range(1,121))
    assert {job['batch_id'] for job in claimed} == {ident}
    assert http.get('/api/series').json['series'][0]['active'] == 120


def test_idempotent_submission_and_changed_payload(client):
    http, headers, store = client
    ident, body = create(client)
    repeat = http.post('/api/series',json=body,headers=headers)
    assert repeat.json['id'] == ident and repeat.json['existing']
    assert store.summary()['total'] == 3
    body['name'] = 'Another season'
    assert http.post('/api/series',json=body,headers=headers).status_code == 400


def test_concurrent_batch_submission_is_atomic(tmp_path):
    store = Store(tmp_path)
    def add():
        return store.add_batch('Demo',[entry(1),entry(2)],'video','720','browser','a'*32)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _:add(),range(4)))
    assert len({result['id'] for result in results}) == 1
    assert store.summary()['total'] == 2


def test_capacity_failure_is_atomic_and_completed_are_skipped(client, monkeypatch):
    http, headers, store = client
    saved = store.add(entry(1)['url'],'video','720','browser')
    store.update(saved['id'],status='complete')
    monkeypatch.setattr(Store,'queue_limit',1)
    preview = http.post('/api/series/preview',json={'entries':[entry(1),entry(2),entry(3)]},headers=headers).json
    body = {'name':'Demo','entries':preview['entries'],'token':preview['token']}
    assert http.post('/api/series',json=body,headers=headers).status_code == 400
    assert store.batches() == [] and store.summary()['total'] == 1
    body['entries'] = body['entries'][:2]
    response = http.post('/api/series',json=body,headers=headers)
    assert response.json['added'] == response.json['skipped'] == 1


def test_pause_resume_restart_and_retry_only_failed(client):
    http, headers, store = client
    ident, _ = create(client)
    first = store.claim()
    http.post(f'/api/series/{ident}/pause',headers=headers)
    assert Store(store.root).claim() is None
    assert store.get(first['id'])['status'] == 'downloading'
    Store(store.root).recover()
    assert store.get(first['id'])['status'] == 'failed'
    http.post(f'/api/series/{ident}/resume',headers=headers)
    second = store.claim();store.update(second['id'],status='complete')
    http.post(f'/api/series/{ident}/cancel',headers=headers)
    assert [job['status'] for job in store.batch_jobs(ident)] == ['failed','complete','cancelled']
    http.post(f'/api/series/{ident}/retry',headers=headers)
    assert [job['status'] for job in store.batch_jobs(ident)] == ['queued','complete','queued']
    assert store.claim()['position'] == 1


def test_switch_episode_source_preserves_group_and_does_not_race_download(client):
    http, headers, store = client
    ident, _ = create(client)
    job = store.batch_jobs(ident)[0]
    body = {'url':'https://other.example.org/episode-1','backups':['https://backup.example.org/episode-1'],'mode':'browser'}
    response = http.post(f'/api/jobs/{job["id"]}/source',json=body,headers=headers)
    assert response.json['batch_id'] == ident and response.json['position'] == 1
    assert response.json['url'] == body['url']
    store.claim()
    assert http.post(f'/api/jobs/{job["id"]}/source',json=body,headers=headers).status_code == 400
    store.update(job['id'],status='cancelling')
    assert not store.begin_source(job['id'],entry(1)['url'])
    assert store.get(job['id'])['status'] == 'cancelling'


def test_series_retry_skips_episode_queued_elsewhere(client):
    http, headers, store = client
    ident, _ = create(client)
    job = store.batch_jobs(ident)[0]
    store.update(job['id'],status='failed')
    other = store.add(job['url'],job['kind'],job['quality'],job['mode'])
    result = http.post(f'/api/series/{ident}/retry',headers=headers)
    assert result.json['skipped'] == 1 and result.json['retried'] == 0
    assert store.get(job['id'])['status'] == 'failed'
    assert store.get(other['id'])['status'] == 'queued'


def test_archive_stops_reading_when_client_disconnects(tmp_path):
    from mediahub.series import archive_stream
    path = tmp_path/'large.mp4'
    with path.open('wb') as output:
        output.truncate(8 * 1024**2)
    before = set(threading.enumerate())
    stream = archive_stream([(path,'Episode 1.mp4')])
    assert next(stream).startswith(b'PK')
    stream.close()
    assert not [thread for thread in threading.enumerate() if thread not in before and thread.name=='series-archive']


def test_retry_episode_stays_in_its_series(client):
    http, headers, store = client
    ident, _ = create(client)
    job = store.batch_jobs(ident)[0]
    store.update(job['id'],status='failed')
    result = http.post(f'/api/jobs/{job["id"]}/retry',headers=headers)
    assert result.status_code == 201 and result.json['id'] == job['id']
    assert len(store.batch_jobs(ident)) == 3


def test_backup_download_is_isolated_and_reports_actual_source(client, monkeypatch):
    http, headers, store = client
    ident, _ = create(client,entries=[entry(1,backups=['https://other.example.org/ep-1'])])
    job = store.claim()
    attempts=[]
    def command(job, directory):
        attempts.append((job['url'], directory))
        if len(attempts)==1:
            script="from pathlib import Path; import sys; Path(sys.argv[1],'partial').write_text('incomplete'); print('ERROR: Browser could not activate Play'); sys.exit(1)"
        else:
            script="from pathlib import Path; import sys,json; p=Path(sys.argv[1],'finished.mp4'); assert not (p.parent/'partial').exists();p.write_bytes(b'media');print('RESULT:'+json.dumps({'filepath':str(p),'title':'Episode 1'}))"
        return [sys.executable,'-c',script,str(directory)]
    monkeypatch.setattr('mediahub.worker.command',command)
    Worker(store).download(job)
    saved=store.get(job['id'])
    assert saved['status']=='complete' and saved['active_url']=='https://other.example.org/ep-1'
    assert not attempts[0][1].exists() and attempts[1][1].exists()
    log=(store.root/'downloads'/job['id']/'download.log').read_text()
    assert 'source 2/2' in log and 'Browser could not activate Play' in log


def test_completed_series_zip_streams_ordered_files_only(client):
    http, headers, store = client
    ident, _ = create(client)
    for job in store.batch_jobs(ident)[:2]:
        folder=store.root/'downloads'/job['id'];folder.mkdir(parents=True)
        path=folder/'video.mp4';path.write_bytes(bytes([job['position']])*100000)
        store.update(job['id'],status='complete',filename=str(path.relative_to(store.root)))
    result=http.get(f'/api/series/{ident}/archive')
    assert result.status_code==200 and result.mimetype=='application/zip'
    with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
        assert archive.namelist()==['0001 - Episode_1.mp4','0002 - Episode_2.mp4']
        assert archive.testzip() is None and len(archive.read(archive.namelist()[1]))==100000
    assert not list(store.root.glob('*.zip'))


def test_source_bookmarks_and_csrf(client):
    http,headers,store=client
    body={'name':'My source','url':'https://media.example.org/','mode':'browser'}
    assert http.post('/api/sources',json=body).status_code==403
    result=http.post('/api/sources',json=body,headers=headers)
    assert result.status_code==201
    assert http.get('/api/sources').json['sources'][0]['name']=='My source'
    http.delete('/api/sources/'+result.json['id'],headers=headers)
    assert not store.sources()


def test_discovery_result_is_reviewed_and_revalidated(client, monkeypatch):
    http,headers,store=client
    monkeypatch.setattr('mediahub.series.discover_page',lambda *args:{'title':'Demo','entries':[entry(1),entry(2)],'truncated':False})
    response=http.post('/api/series/discover',json={'url':'https://media.example.org/series'},headers=headers)
    assert response.status_code==200 and len(response.json['entries'])==2 and store.summary()['total']==0
    monkeypatch.setattr('mediahub.series.discover_page',lambda *args:{'entries':[entry(1,url='http://127.0.0.1/private')]})
    assert http.post('/api/series/discover',json={'url':'https://media.example.org/series'},headers=headers).status_code==400
