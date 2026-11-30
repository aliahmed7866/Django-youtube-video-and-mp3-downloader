import socket
import threading
import time

import pytest
from werkzeug.serving import make_server, WSGIRequestHandler

from mediahub.app import create_app
from mediahub.anime_search import SearchManager, group_results, search_url, validate_provider
from mediahub.anime_probe import RESULTS
from mediahub.series_discover import LINKS
from mediahub import browser_probe, browser_network
from test_player_controls import controls_driver


def provider(ident='one'):
    return dict(id=ident, name=ident, search_url=f'https://{ident}.example.org/?s={{query}}', profile='generic', enabled=True)


def finish(manager, ident):
    deadline = time.monotonic()+5
    while not (job := manager.get(ident))['done']:
        assert time.monotonic() < deadline
        time.sleep(.01)
    return job


@pytest.mark.parametrize('template', ['http://127.0.0.1/?q={query}', 'https://{query}.example.org/',
    'file:///tmp/{query}', 'https://name:secret@site.example.org/?q={query}',
    'https://site.example.org/?q=hello', 'https://site.example.org/?q={query}&x={query}',
    'https://site.example.org/#{query}', 'https://site.example.org/{other}?q={query}'])
def test_search_template_rejects_private_and_invalid_addresses(template):
    with pytest.raises(ValueError):
        validate_provider({'name':'Source', 'search_url':template})


def test_query_encoding_does_not_add_parameters_or_change_host():
    assert search_url(provider(), 'A&B / 日本?') == 'https://one.example.org/?s=A%26B%20%2F%20%E6%97%A5%E6%9C%AC%3F'


def test_partial_results_isolate_failures_and_keep_languages(tmp_path):
    waiting = threading.Event()
    def run(source, query, root, cancelled):
        if source['id'] == 'broken':
            waiting.wait(2)
            raise ValueError('HTTP 403 at https://broken.example.org/private?token=secret')
        return {'results':[{'title':'Demo (Dub)', 'url':'https://one.example.org/series/demo-dub','languages':['dub']},
                           {'title':'Offsite','url':'https://advert.example.org/series/demo','languages':['sub']}]}
    manager = SearchManager(tmp_path, run)
    start = manager.start('Demo',[provider(),provider('broken')])
    deadline = time.monotonic()+2
    while manager.get(start['id'])['sources'][0]['status'] != 'ok':
        assert time.monotonic()<deadline
        time.sleep(.01)
    partial=manager.get(start['id'])
    assert not partial['done'] and partial['groups'][0]['versions'][0]['languages'] == ['dub']
    with pytest.raises(ValueError,match='running'):
        manager.start('Other',[provider()])
    waiting.set();job=finish(manager,start['id'])
    assert len(job['groups'])==1 and job['sources'][1]['status']=='error'
    assert 'token=secret' not in job['sources'][1]['message']
    assert not manager.cache


def test_cache_config_invalidation_refresh_and_cancellation(tmp_path):
    calls=[]
    def run(source,query,root,cancelled):
        calls.append(source['id'])
        if query=='slow': cancelled.wait(2)
        return {'results':[]}
    manager=SearchManager(tmp_path,run)
    first=manager.start('Demo',[provider()]);finish(manager,first['id'])
    cached=manager.start('demo',[provider()]);assert cached['cached'] and len(calls)==1
    refreshed=manager.start('demo',[provider()],True);finish(manager,refreshed['id']);assert len(calls)==2
    changed=manager.start('demo',[provider('other')]);finish(manager,changed['id']);assert len(calls)==3
    slow=manager.start('slow',[provider()]);assert manager.cancel(slow['id'])
    assert finish(manager,slow['id'])['cancelled']
    assert not manager.cancel('missing')


def test_group_only_equivalent_titles_and_keep_variants():
    def row(title, suffix, language):
        return dict(title=title,url='https://one.example.org/series/'+suffix,languages=[language] if language else [])
    groups=group_results([dict(id='one',name='One',results=[row('Demo','sub','sub'),row('Demo (Dub)','dub','dub'),
        row('Demo Season 2','season-2','sub'),row('Another Name','alt','')])])
    assert len(groups)==3 and len(groups[0]['versions'])==2
    assert groups[-1]['versions'][0]['languages']==[]


def test_source_settings_persist_and_do_not_reseed_deleted_sources(tmp_path):
    app=create_app(tmp_path);http=app.test_client();http.get('/')
    with http.session_transaction() as session:headers={'X-CSRF-Token':session['csrf']}
    sources=http.get('/api/anime/sources').json['sources'];assert len(sources)==3
    assert http.post('/api/anime/search',json={'query':'Demo'}).status_code==403
    for source in sources:
        assert http.delete('/api/anime/sources/'+source['id'],headers=headers).status_code==204
    assert not create_app(tmp_path).test_client().get('/api/anime/sources').json['sources']
    assert http.post('/api/anime/search',json={'query':'Demo'},headers=headers).status_code==400
    value={k:v for k,v in provider().items() if k!='id'}
    saved=http.post('/api/anime/sources',json=value,headers=headers);assert saved.status_code==200
    value['enabled']=False
    assert http.put('/api/anime/sources/'+saved.json['id'],json=value,headers=headers).status_code==200
    assert not create_app(tmp_path).test_client().get('/api/anime/sources').json['sources'][0]['enabled']
    assert http.post('/api/anime/search',json={'query':['Demo']},headers=headers).status_code==400
    assert http.post('/api/anime/search',json={'query':'?!'},headers=headers).status_code==400
    assert http.get('/api/anime/search/missing').status_code==404


def extract(driver, html, script, *args):
    driver.script('document.body.innerHTML=arguments[0]',html)
    return driver.script("const location={href:'https://one.example.org/search',hostname:'one.example.org'};\n"+script,*args)


def test_card_parser_reads_labels_and_excludes_sidebar_and_unrelated_titles(controls_driver):
    html='''<main><div class="postbody"><div class="listupd">
      <article class="bs"><a href="https://one.example.org/series/demo" title="Demo"><span>Sub</span></a></article>
      <article class="bs"><a href="https://one.example.org/series/demo-dub" title="Demo (Dub)"><span>Dub</span></a></article>
      <article><a href="https://one.example.org/series/demo-unknown" title="Demo Season 2">Complete</a></article>
      <article><a href="https://one.example.org/series/other" title="Other">Sub Dub</a></article>
      <article><a href="https://advert.example.org/series/demo" title="Demo advert">Sub</a></article>
      </div></div><aside><a title="Demo popular" href="https://one.example.org/series/sidebar">Sub</a></aside></main>'''
    value=extract(controls_driver,html,RESULTS,'wordpress','Demo','')
    assert [r['languages'] for r in value['results']]==[['sub'],['dub'],[]]
    assert len(extract(controls_driver,html,RESULTS,'generic','Demo','')['results'])==3
    empty=extract(controls_driver,'<div class="postbody"><div class="listupd">Not Found</div></div>',RESULTS,'wordpress','Demo','')
    assert empty['empty'] and not empty['results']


def test_episode_language_selection_does_not_mix_tracks(controls_driver):
    html='''<a href="https://one.example.org/ep-1">New Episode 1</a>
      <div class="episodes"><a href="https://one.example.org/ep-1">Episode 1 English Subbed</a>
      <a href="https://one.example.org/ep-2">Episode 2 English Dubbed</a>
      <a href="https://one.example.org/ep-3">Episode 3</a></div>
      <a href="https://one.example.org/bangumi/demo/title/p-4-dub">4</a>
      <a href="https://one.example.org/ep-5">Episode 5 Sub</a><a href="https://one.example.org/ep-5">Episode 5 Dub</a>'''
    sub=extract(controls_driver,html,LINKS,'sub');dub=extract(controls_driver,html,LINKS,'dub')
    assert [e['number'] for e in sub['entries']]==[1]
    assert 'Subbed' in sub['entries'][0]['label']
    assert [e['number'] for e in dub['entries']]==[2,4]
    assert dub['languages']=={'sub':1,'dub':2,'unknown':2}
    assert len(extract(controls_driver,html,LINKS,'all')['entries'])==5


@pytest.fixture
def anime_ui(tmp_path,monkeypatch):
    binary,executable=browser_probe.browser_tools()
    if not binary or not executable:pytest.skip('Chromium and ChromeDriver required')
    # App navigation is ordinary browsing; downloader popup/redirect guards are
    # tested separately and would prevent following the editor's local links.
    monkeypatch.setattr(browser_probe,'GUARD','')
    app=create_app(tmp_path/'data')
    def runner(source,query,root,cancel):
        host=source['search_url'].split('/')[2]
        return {'results':[{'title':query,'url':f'https://{host}/series/demo-sub','languages':['sub']},
                           {'title':query+' (Dub)','url':f'https://{host}/series/demo-dub','languages':['dub']}]}
    app.extensions['anime_search'].runner=runner
    def discover(url,root,language):
        assert language=='dub' and url.endswith('demo-dub')
        return {'title':'Demo','entries':[dict(url=url+'/ep-1',label='Episode 1 English Dubbed'),dict(url=url+'/ep-2',label='Episode 2 English Dubbed')]}
    monkeypatch.setattr('mediahub.series.discover_page',discover)
    class Quiet(WSGIRequestHandler):
        def log(self,*args,**kwargs):pass
    server=make_server('127.0.0.1',0,app,threaded=True,request_handler=Quiet)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    def local(host,port):
        if host!='127.0.0.1' or port!=server.server_port:raise OSError('External network disabled in UI fixture')
        return socket.create_connection((host,port))
    monkeypatch.setattr(browser_network,'dial_public',local)
    try:
        with browser_network.public_proxy(server.server_port) as proxy, browser_probe.browser_session(binary,executable,proxy,tmp_path) as driver:
            yield driver, f'http://127.0.0.1:{server.server_port}', app.extensions['store']
    finally:
        server.shutdown();thread.join(timeout=2)


def test_mobile_search_dub_to_episode_queue(anime_ui):
    driver,url,store=anime_ui
    driver.cdp('Emulation.setDeviceMetricsOverride',width=360,height=800,deviceScaleFactor=1,mobile=True)
    driver.call('/url',{'url':url})
    def wait(expression):
        deadline=time.monotonic()+10
        while not driver.script('return '+expression):
            assert time.monotonic()<deadline,expression
            time.sleep(.05)
    wait('document.querySelector("#anime-providers input")')
    driver.script('document.querySelector("#anime-query").value="Demo";document.querySelector("#anime-form").requestSubmit()')
    wait('document.querySelector("#anime-status").textContent.includes("Finished")')
    assert driver.script('return document.querySelectorAll(".anime-card").length')==1
    driver.script('document.querySelector("#anime-language").value="dub";document.querySelector("#anime-language").dispatchEvent(new Event("change"))')
    assert driver.script('return [...document.querySelectorAll(".anime-language")].every(e=>e.textContent==="Dub")')
    assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    driver.script('document.querySelector("#anime-results button").click()')
    wait('!document.querySelector("#series-preview").hidden')
    assert driver.script('return document.querySelector("#series-language").value')=='dub'
    assert driver.script('return document.querySelector("#series-name").value').endswith('Dub')
    driver.script('document.querySelector("#queue-series").click()')
    wait('document.querySelector("#series-status").textContent.includes("2 episodes queued")')
    assert len(store.list())==2 and all('demo-dub' in job['url'] for job in store.list())
    assert {job['mode'] for job in store.list()}=={'browser'}


def test_strict_language_filter_overrides_remembered_card_choice(anime_ui):
    driver,url,_=anime_ui
    driver.call('/url',{'url':url})
    deadline=time.monotonic()+5
    while not driver.script('return typeof renderAnime === "function"'):
        assert time.monotonic()<deadline
        time.sleep(.05)
    selected=driver.script('''
      const version={source_id:'one',source_name:'One',title:'Demo',url:'https://one.example.org/series/demo',languages:['sub','dub']};
      animeJob={id:'fixture',query:'Demo',done:true,sources:[],groups:[{title:'Demo',versions:[version]}]};
      animeChoices.set(version.source_id+version.url,'dub');
      document.querySelector('#anime-language').value='sub';renderAnime();
      const select=document.querySelector('#anime-results select');
      animeEpisodes=async (url,title,language)=>{window.__selectedLanguage=language};
      document.querySelector('#anime-results button').click();
      return {value:select.value,disabled:select.disabled,chosen:window.__selectedLanguage};
    ''')
    assert selected=={'value':'sub','disabled':True,'chosen':'sub'}
