"""Interrupted phone requests, idempotent search and the Chia HTML reader."""
from email.message import Message
from io import BytesIO
from types import SimpleNamespace

import pytest

from mediahub import anime_probe, chia_search
from mediahub.app import create_app
from test_anime import anime_ui, finish
from test_anime_ui import wait

HOST = 'https://chia-anime.su'
URL = HOST + '/browse?keyword=Fullmetal'
CARD = """
<div class="flw-item">
  <div class="film-poster"><span class="tick-sub"><i></i>51</span><span class="tick-dub">48</span>
  <a class="film-poster-ahref" href="/watch/first"></a></div>
  <h3><a href="/detail/first#title">Fullmetal <b>Alchemist</b></a></h3>
</div>"""
PAGE = """
<main><section class="block_area">
<h2><span>Search results</span> for Fullmetal</h2>
""" + CARD + CARD + '<aside>' + CARD.replace('first', 'ad') + '</aside>' + """
</section><section class="block_area"><h2>Suggested</h2>""" + CARD.replace('first', 'suggestion') + '</section></main>'


def test_chia_html_avoids_browser_and_filters_cards(tmp_path, monkeypatch):
    def no_browser(*args):
        pytest.fail('A readable search grid must not start Chromium')

    monkeypatch.setattr(anime_probe, 'search', no_browser)
    monkeypatch.setattr(chia_search, 'fetch_grid', lambda url: (url, PAGE))
    result = anime_probe.search_page(URL, 'chia', 'Fullmetal', tmp_path)
    assert result['results'] == [dict(title='Fullmetal Alchemist', url=HOST+'/detail/first',
                                      counts={'sub':51,'dub':48}, languages=['sub','dub'],
                                      episodes_url=HOST+'/watch/first')]
    for wrong in ('/watch/unrelated', 'https://example.org/watch/first', 'http://127.0.0.1/watch/first'):
        monkeypatch.setattr(chia_search, 'fetch_grid', lambda url: (url, PAGE.replace('/watch/first', wrong)))
        assert 'episodes_url' not in chia_search.read_catalog(URL)['results'][0]


def test_chia_only_falls_back_for_unknown_layout(monkeypatch, tmp_path):
    monkeypatch.setattr(anime_probe, 'search', lambda *args: 'browser')
    for html, expected in (('<main>Loading…</main>', 'browser'),
                           (PAGE.replace(CARD, 'No animes found.'), {'results':[], 'notice':''})):
        monkeypatch.setattr(chia_search, 'fetch_grid', lambda url: (url, html))
        assert anime_probe.search_page(URL, 'chia', 'Fullmetal', tmp_path) == expected
    monkeypatch.setattr(chia_search, 'fetch_grid', lambda url: (url, '<main>Verify you are human</main>'))
    with pytest.raises(ValueError, match='verification'):
        anime_probe.search_page(URL, 'chia', 'Fullmetal', tmp_path)
    assert anime_probe.search_page('https://other.example.org/browse?keyword=Fullmetal', 'chia', 'Fullmetal', tmp_path) == 'browser'


def test_catalog_fetch_keeps_https_scope_access_errors_and_size_limit(monkeypatch):
    connections = []
    replies = []

    class Reply(BytesIO):
        def __init__(self, status, location='', html=PAGE):
            super().__init__(html.encode())
            self.status, self.headers = status, Message()
            self.headers['Content-Type'] = 'text/html'
            self.headers['Location'] = location
            self.getheader = self.headers.get

    def request(method, path, headers):
        assert method == 'GET' and path == '/browse?keyword=Fullmetal'
        assert 'Cookie' not in headers and 'Authorization' not in headers

    def connect(host, timeout):
        connections.append(host)
        return SimpleNamespace(request=request, getresponse=lambda: replies.pop(0), close=lambda: None)

    monkeypatch.setattr(chia_search, 'CatalogConnection', connect)
    for target in ('http://chia-anime.su/browse?keyword=Fullmetal','https://127.0.0.1/',
                   'https://chia-anime.su:8000/browse?keyword=Fullmetal','https://example.org/',
                   'https://chia-anime.su/account'):
        replies.append(Reply(302, target))
        with pytest.raises(ValueError):
            chia_search.read_catalog(URL)
    assert connections == ['chia-anime.su']*5
    replies.extend([Reply(301, URL.replace('://', '://www.')), Reply(200)])
    assert chia_search.read_catalog(URL)['results'][0]['url'].startswith('https://www.chia-anime.su/')
    for code in (403, 429):
        replies.append(Reply(code))
        with pytest.raises(ValueError, match='HTTP '+str(code)):
            chia_search.read_catalog(URL)
    replies.append(Reply(200, html='x'*(chia_search.LIMIT+1)))
    assert chia_search.read_catalog(URL) is None


def test_request_key_preserves_active_finished_and_cached_results(tmp_path):
    app = create_app(tmp_path)
    manager = app.extensions['anime_search']
    calls = []

    def run(source, query, root, cancelled):
        calls.append(query)
        return {'results': []}

    manager.runner = run
    http = app.test_client()
    http.get('/')
    with http.session_transaction() as session:
        headers = {'X-CSRF-Token':session['csrf']}
    settings = http.get('/api/anime/sources').json
    payload = dict(query='Fullmetal', source_id=settings['sources'][0]['id'], request_id='1'*32,
                   search_instance=settings['search_instance'], fresh=True)

    def start(**changes):
        return http.post('/api/anime/search', json={**payload, **changes}, headers=headers)

    assert start(request_id='../bad').status_code == 400
    assert start(search_instance='old').status_code == 409
    assert not calls
    ident = start().json['id']
    assert start().json['id'] == ident == '1'*32
    finish(manager, ident)
    assert start().json['done'] is True
    assert start(query='different').status_code == 409
    another = start(request_id='2'*32, fresh=False).json
    assert another['cached'] and '_request' not in another
    assert calls == ['Fullmetal']


def test_mobile_lost_reply_and_progress_resume_without_duplicate_search(anime_ui):
    driver, url, store = anime_ui
    driver.cdp('Emulation.setDeviceMetricsOverride',width=360,height=800,deviceScaleFactor=1,mobile=True)
    driver.call('/url', {'url':url+'#anime'})
    wait(driver,"typeof searchAnime==='function' && document.querySelector('#anime-providers input')")
    driver.script("""
      animeReconnectDelays.fill(50);
      const real=window.fetch;
      window.posts=[];window.reads=0;
      window.fetch=async(url,options)=>{
        if(url==='/api/anime/search'){
          const response=await real(url,options);
          posts.push(JSON.parse(options.body).request_id);
          if(posts.length===1)throw new TypeError('Failed to fetch');
          return response;
        }
        if(url.startsWith('/api/anime/search/') && ++reads===1)throw new TypeError('Failed to fetch');
        return real(url,options);
      };
      $('#anime-query').value='Fullmetal';
      $('#anime-form').requestSubmit();
    """)
    wait(driver,"$('#anime-status').textContent.includes('Finished')")
    assert driver.script('return posts.length===2 && posts[0]===posts[1] && posts[0]===animeJob.id')
    assert driver.script("return $('.anime-card h3').textContent") == 'Fullmetal'
    # Use a new title so the server always returns a pending snapshot first.
    driver.script("window.reads=0; $('#anime-query').value='Another'; $('#anime-form').requestSubmit()")
    wait(driver,"$('#anime-status').textContent.includes('Finished') && $('.anime-card h3')?.textContent==='Another'")
    assert driver.script('return reads>=2 && posts.length===3')
    assert not store.list()


def test_mobile_three_retries_cancel_and_direct_search_link(anime_ui):
    driver, url, _ = anime_ui
    driver.cdp('Emulation.setDeviceMetricsOverride',width=320,height=760,deviceScaleFactor=1,mobile=True)
    driver.call('/url', {'url':url+'#anime'})
    wait(driver,"typeof searchAnime==='function' && document.querySelector('#anime-providers input')")
    driver.script("""
      animeReconnectDelays.fill(50);
      const real=window.fetch;
      window.trials=0;
      window.fetch=async(url,options)=>{
        if(url==='/api/anime/search'){trials++;throw new TypeError('Failed to fetch')}
        return real(url,options);
      };
      $('#anime-query').value='Fullmetal A&B';
      $('#anime-form').requestSubmit();
    """)
    wait(driver,"$('#anime-results .anime-empty button')")
    assert driver.script('return trials') == 4
    assert driver.script("return $('#anime-status').textContent.includes('Cannot reach Media Hub')")
    assert driver.script("return $('#anime-results a').href.includes('Fullmetal%20A%26B')")
    assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    driver.script("animeReconnectDelays.fill(1000); $('#anime-results button').click()")
    wait(driver,"$('#anime-status').textContent.includes('Retry 1 of 3')")
    driver.script("$('#anime-cancel').click()")
    wait(driver,"$('#anime-status').textContent==='Search stopped.'")
    driver.script("window.setTimeout(()=>window.checked=trials,1150)")
    wait(driver,'window.checked')
    assert driver.script('return window.checked') == 5
