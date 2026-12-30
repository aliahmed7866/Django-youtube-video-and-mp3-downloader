"""Library, selection and handoff regressions using local fixtures only."""
import shutil

import pytest

from mediahub.app import create_app
from test_anime import anime_ui
from test_anime_ui import wait
from test_subtitles import video
from test_ui_alignment import viewport
from test_vlc import saved


@pytest.fixture
def library(tmp_path):
    app = create_app(tmp_path)
    client = app.test_client()
    client.get('/')
    with client.session_transaction() as session:
        headers = {'X-CSRF-Token': session['csrf']}
    return client, headers, app.extensions['store']


def large_collection(store, count=240):
    entries = [dict(label=f'Episode {i}', url=f'https://example.org/page-{i}', backups=[])
               for i in range(1, count + 1)]
    group = store.add_batch('Quiet coast', entries, 'video', '720', 'auto', 'b' * 32)
    return group['id'], store.batch_jobs(group['id'])


def test_library_search_filters_before_history_limit(library):
    client, headers, store = library
    group, items = large_collection(store)
    store.update(items[0]['id'], title='Île 100%_Nord', status='failed', active_url='https://m.youtube.com/watch?v=12345678901')
    assert items[0]['id'] not in {job['id'] for job in client.get('/api/jobs').json['jobs']}
    search = '/api/jobs/search?limit=1'
    assert client.post(search, json={}).status_code == 403
    for body in ({'text': 1}, {'text': 'x' * 257}, {'media': 'fake'}, {'platform': []}, {'status': 'bad'}):
        assert client.post(search, headers=headers, json=body).status_code == 400
    body = dict(text='île 100%_', status='failed', media='video', platform='YouTube')
    page = client.post(search, headers=headers, json=body).json
    assert not page['more'] and page['jobs'][0]['id'] == items[0]['id']
    assert page['total'] == 240 and page['counts']['queued'] == 239
    assert not client.post(search, headers=headers, json={**body, 'platform': 'web'}).json['jobs']
    page = client.post(search, headers=headers, json={'text': 'coast', 'status': 'active'}).json
    assert page['more'] and len(page['jobs']) == 1 and page['jobs'][0]['batch_id'] == group


def test_editor_handoff_copies_locally_only_after_post_and_preserves_original(library, video):
    client, headers, store = library
    job, path = saved(store, title='Clip <A>')
    shutil.copyfile(video, path)
    url = '/api/editor/import/' + job['id']
    assert 'Clip &lt;A&gt;' in client.get('/editor?job=' + job['id']).text
    store.update(job['id'], title='Clip / sample.MP4')
    assert client.post(url).status_code == 403
    assert not client.get('/api/editor').json['assets']
    result = client.post(url, headers=headers)
    assert result.status_code == 201
    asset = result.json
    assert asset['name'] == 'Clip sample.mp4'
    assert asset['kind'] == 'video' and asset['size'] == path.stat().st_size
    endpoint = '/api/editor/assets/' + asset['id']
    assert client.get(endpoint + '/file').data == video.read_bytes()
    assert client.delete(endpoint, headers=headers).status_code == 204
    assert path.read_bytes() == video.read_bytes()
    assert store.get(job['id'])['status'] == 'complete'


def test_editor_rejects_missing_unfinished_and_oversized_files(library, monkeypatch):
    client, headers, store = library
    job, path = saved(store)
    url = '/api/editor/import/' + job['id']
    monkeypatch.setattr('mediahub.editor.UPLOAD_LIMIT', 8)
    assert client.post(url, headers=headers).status_code == 413
    path.unlink()
    assert client.post(url, headers=headers).status_code == 400
    assert client.get('/api/jobs?sizes=1').json['jobs'][0]['file_bytes'] == 0
    path.symlink_to(store.root / 'secret')
    assert client.post(url, headers=headers).status_code == 400
    store.update(job['id'], status='downloading')
    assert client.post(url, headers=headers).status_code == 400
    assert not client.get('/api/editor').json['assets']
    assert not list((store.root / 'editor' / 'assets').iterdir())


def test_large_library_search_watch_filter_and_stable_rows(anime_ui):
    driver, url, store = anime_ui
    group, items = large_collection(store, 225)
    for job in items[:2]:
        saved(store, job, title='The first day' if job == items[0] else 'Tomorrow')
    with store.connect() as db:
        db.execute('UPDATE jobs SET watched=1 WHERE id=?', (items[0]['id'],))
    viewport(driver, 360)
    driver.call('/url', {'url': url + '#library'})
    wait(driver, 'document.querySelector(".series-card")')
    driver.script("""
        $('#search').value='unrelated';
        $('#search').dispatchEvent(new Event('input'));
        $('#clear-filters').click();
    """)
    assert driver.script("return $('#jobs').getAttribute('aria-busy') === 'false' && $('#empty').hidden")
    driver.script("""$('#search').value='first day'; $('#search').dispatchEvent(new Event('input'))""")
    wait(driver, """$('#jobs h3')?.textContent==='The first day'""")
    driver.script("""$('.episode-label').click()""")
    wait(driver, """$('.series-management') && $('#jobs').children.length===60""")
    assert driver.script("return !$('#load-more').hidden && $('#count').textContent === '225'")
    driver.script("""$('#load-more').click()""")
    wait(driver, """$('#jobs').children.length===120""")
    driver.script("""$('#library-toggle').click(); $('#unwatched').click()""")
    assert driver.script("return !$('.watched') && $('#jobs h3').textContent === 'Tomorrow'")
    driver.script("""
        $('#clear-filters').click();
        window.firstRow = $('#jobs').firstElementChild;
        $('.job-more').open = true;
        $('.job-more summary').focus();
    """)
    store.update(items[4]['id'], status='downloading', progress=12)
    driver.script('refresh()')
    wait(driver, """$('.job[data-status="downloading"] progress')?.value===12""")
    assert driver.script("""return window.firstRow === $('#jobs').firstElementChild &&
                            $('.job-more').open && document.activeElement === $('.job-more summary')""")
    assert driver.script("return location.hash") == '#library/' + group


def test_pasting_multiple_links_still_requires_review(anime_ui):
    driver, url, store = anime_ui
    viewport(driver, 320)
    driver.call('/url', {'url': url + '#download'})
    wait(driver, 'typeof pasteBatch === "function" && document.querySelector("#anime-providers input")')
    driver.script(r"""
        const data = new DataTransfer();
        data.setData('text/plain', Array.from({length:500},(_,i)=>'https://example.org/item-'+i).join('\n'));
        $('#url').dispatchEvent(new ClipboardEvent('paste',{clipboardData:data, cancelable:true}));
    """)
    wait(driver, """$('#episode-list').children.length===500""")
    assert not store.list()
    assert driver.script("""
        return !$('.single-composer').offsetHeight && !$('#episode-list textarea') &&
          $('#queue-series').getBoundingClientRect().bottom <= innerHeight && document.documentElement.scrollWidth <= innerWidth
    """)
    driver.script("""
        $('#range-toggle').click();
        $('#episode-from').value=401;
        $('#episode-to').value=402;
        $('#range-episodes').click();
        $('#series-name').value='Selected';
        $('#episode-list .episode-more').click();
    """)
    wait(driver, """$('#episode-list textarea')""")
    assert driver.script("return $('#episode-count').textContent") == '2 of 500 items selected'
    driver.script("$('#queue-series').click()")
    wait(driver, """$('.series-management') && $('#jobs').children.length === 2""")
    assert {job['url'] for job in store.list()} == {'https://example.org/item-400', 'https://example.org/item-401'}


def test_anime_version_chosen_on_one_card_survives_filter_changes(anime_ui):
    driver, url, _ = anime_ui
    viewport(driver, 320)
    driver.call('/url', {'url': url + '#anime'})
    wait(driver, 'document.querySelector("#anime-providers input")')
    driver.script("$('#anime-query').value='Example'; $('#anime-form').requestSubmit()")
    wait(driver, """$('#anime-status').textContent.includes('Finished') && $('.anime-card > select')""")
    driver.script("""
        const select = $('.anime-card > select');
        select.value = [...select.options].find(option=>option.textContent.includes('Dub')).value;
        select.dispatchEvent(new Event('change'));
        $('#anime-language').value='sub'; $('#anime-language').dispatchEvent(new Event('change'));
        $('#anime-language').value='all'; $('#anime-language').dispatchEvent(new Event('change'));
    """)
    assert driver.script("return document.querySelectorAll('.anime-card button').length") == 1
    assert driver.script("return $('.anime-card .anime-actions a').href.endsWith('demo-dub')")
    driver.script("$('.anime-card button').click()")
    wait(driver, """!$('#series-preview').hidden""")
    assert driver.script("return $('#series-language').value==='dub' && !$('.single-composer').offsetHeight")
    driver.script("$('#back-to-search').click()")
    assert driver.script("return $('.anime-card > select').selectedOptions[0].textContent.includes('Dub')")
