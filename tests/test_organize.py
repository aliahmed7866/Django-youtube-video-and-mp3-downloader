import sqlite3
import sys

import pytest

from mediahub.organize import identify
from mediahub.store import Store
from mediahub.worker import Worker
from test_series import client, create
from test_vlc import saved


def test_upgrade_automatically_indexes_old_library_beyond_history_limit(tmp_path):
    with sqlite3.connect(tmp_path / 'jobs.sqlite3') as db:
        db.execute('''CREATE TABLE jobs (id TEXT PRIMARY KEY, url TEXT, kind TEXT,
                    quality TEXT, status TEXT, progress REAL, title TEXT, filename TEXT,
                    error TEXT, created REAL)''')
        db.execute('''CREATE TABLE batches (id TEXT PRIMARY KEY, name TEXT, created REAL,
                     paused INTEGER DEFAULT 0, token TEXT UNIQUE, fingerprint TEXT)''')
        titles = ['Coast.S01E10', 'Coast Season 1 Episode 2', 'Coast S01E1', 'Coast S02E3',
                  'Coast S01E02', 'Coast S01E4 Dub'] + [f'Holiday {i}' for i in range(300)]
        db.executemany("INSERT INTO jobs VALUES (?,?,'video','720','complete',100,?,?,'',?)",
                       [(str(i), f'https://example.org/view/{i}', title, f'{i}.mp4', i)
                        for i, title in enumerate(titles)])
    store = Store(tmp_path)
    group, = store.batches()
    assert group['name'] == 'Coast · Season 1' and group['automatic']
    assert [job['id'] for job in store.batch_jobs(group['id'])] == ['2', '1', '0']
    assert len(store.list(500, singles=True)) == 303
    assert Store(tmp_path).batches() == [group]
    assert store.get('2')['filename'] == '2.mp4'


@pytest.mark.parametrize('title,filename,path,expected', [
    ('Watch Coast Episode 2 English Subbed - Chia Anime', '', '/watch/coast/ep-2', ('Coast · Sub', 2)),
    ('', 'downloads/xxx/Sea_Walks_S02E11.mp4', '/p', ('Sea Walks · Season 2', 11)),
    ('Episode 10', '', '/watch/coast/ep-10', ('Coast', 10)),
    ('', '', '/coast-episode-12-english-dubbed/', ('Coast · Dub', 12)),
    ('', '', '/bangumi/id/coast/p-4-dub', ('Coast · Dub', 4)),
    ('', '', '/shows/coast/episodes/3', ('Coast', 3)),
    ('', '', '/watch/coast?ep=1.5', ('Coast', 1.5)),
    ('Morning Walk Part 2', '', '/clip', ('Morning Walk', 2)),
    ('Episode 2', '', '/ep-2', None), ('Episode 5', '', '/watch/ep-5', None),
    ('Autumn 2020', 'video1080p.mp4', '/show/12', None),
    ('Sea ep 9', '', '/watch/sea/ep-1', None),
    ('Sea ep 1 sub', '', '/sea-ep-1-dub', None),
    ('Film Part 1 Episode 2', '', '/film', None),
    ('Episode 1 & 日本語', '', '/watch/123456789', None),
])
def test_identify_title_file_and_source_without_guessing(title, filename, path, expected):
    match = identify(dict(url='https://example.org'+path, kind='video', title=title, filename=filename))
    assert (match and (match[2], match[1])) == expected


def test_order_recomputed_watch_and_files_retained_undo_persists(client):
    http, headers, store = client
    original, _ = create(client)
    ids = [j['id'] for j in store.batch_jobs(original)]
    jobs = [saved(store, title=f'Waves Episode {n}') for n in [10, 2, 1.5]]
    group, = [b for b in store.batches() if b['automatic']]
    ident = group['id']
    url = '/api/series/'+ident
    assert http.post(url+'/watched', headers=headers, json={'id':jobs[1][0]['id'], 'watched':True}).status_code == 200
    jobs.append(saved(store, title='Waves Episode 1'))
    members = store.batch_jobs(ident)
    assert [j['episode_label'] for j in members] == ['Episode 1','Episode 1.5','Episode 2','Episode 10']
    assert [j['position'] for j in members] == [1, 2, 3, 4]
    assert [j['watched'] for j in members] == [0, 0, 1, 0]
    assert http.post('/api/series/'+original+'/ungroup', headers=headers).status_code == 409
    assert http.post(url+'/ungroup').status_code == 403
    assert http.post(url+'/ungroup', headers=headers).json == {'ungrouped':4}
    store = Store(store.root)
    assert len(store.batches()) == 1 and [j['id'] for j in store.batch_jobs(original)] == ids
    assert store.get(jobs[1][0]['id'])['watched']
    for job, path in jobs:
        assert not store.get(job['id'])['batch_id'] and path.read_bytes() == b'0123456789abcdef'


def test_worker_completion_groups_only_same_series_track_host_and_kind(client, monkeypatch):
    _, _, store = client
    saved(store, title='Shore Episode 3 English Dubbed')
    saved(store, title='Shore Episode 3 English Subbed', kind='audio')
    saved(store, store.add('https://other.example.org/shore-ep-4-sub', 'video', '720'))
    saved(store, title='Shore Episode 1 English Subbed')
    assert not store.batches()
    store.add('https://example.org/shore-ep-2-sub', 'video', '720')
    code = """from pathlib import Path
import sys,json
p=Path(sys.argv[1],'finished.mp4')
p.write_bytes(b'media')
print('RESULT:'+json.dumps({'filepath':str(p),'title':'Shore Episode 2 English Subbed'}))"""
    monkeypatch.setattr('mediahub.worker.command',lambda job, directory: [sys.executable,'-c',code,str(directory)])
    Worker(store).download(store.claim())
    group, = store.batches()
    assert group['name'] == 'Shore · Sub' and group['total'] == 2
    assert len(store.list(singles=True)) == 3
