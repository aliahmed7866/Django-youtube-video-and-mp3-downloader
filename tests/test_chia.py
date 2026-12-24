import pytest

from mediahub.anime_search import validate_provider, search_url
from mediahub.anime_probe import RESULTS
from mediahub.series_discover import LINKS
from mediahub.app import create_app
from test_anime import anime_ui, controls_driver, finish
from test_anime_ui import wait
from test_vlc import saved

HOST = 'https://chia-anime.su'
TEMPLATE = HOST + '/browse?keyword={query}'


def test_copied_chia_url_accepts_examples_and_preserves_other_parameters():
    for input_value in ['Beach', '{query}', 'A%26B', '%7Bquery%7D']:
        source = validate_provider({'name':'Custom','search_url':HOST+'/browse?lang=en&keyword='+input_value})
        assert source['profile']=='chia'
        assert search_url(source, 'A + B') == HOST+'/browse?lang=en&keyword=A%20%2B%20B'
    for bad in [HOST+'/browse?keyword=demo&keyword=dup', HOST+'/browse?keyword=demo&x={query}',
                HOST+'/browse?keyword=abc#demo', HOST+'.example.org/browse?keyword=Beach',
                'https://user:pw@chia-anime.su/browse?keyword=Demo']:
        with pytest.raises(ValueError):
            validate_provider({'name':'Custom','search_url':bad})


def test_saved_source_upgrades_and_search_can_be_limited_to_chia(tmp_path):
    app=create_app(tmp_path)
    with app.extensions['store'].connect() as db:
        db.execute("INSERT INTO anime_sources VALUES ('chosen','My Chia',?,'generic',1)",(TEMPLATE,))
    app=create_app(tmp_path)
    http=app.test_client()
    http.get('/')
    with http.session_transaction() as session:
        headers={'X-CSRF-Token':session['csrf']}
    manager=app.extensions['anime_search']
    calls=[]
    def run(source, query, root, cancelled):
        calls.append((source['id'],source['profile'],search_url(source,query)))
        return {'results': [
            {'title':'Demo Film','url':HOST+'/detail/film','episodes_url':HOST+'/watch/wrong'},
            {'title':'Hidden','url':'http://127.0.0.1/'}, {}, None,
            {'title':'Demo','url':HOST+'/detail/demo','episodes_url':HOST+'/watch/demo',
             'languages':['sub','dub'],'counts':{'sub':10,'dub':9,'extra':1}},
        ]}
    manager.runner=run
    request={'query':'Demo','source_id':'chosen'}
    result=http.post('/api/anime/search',headers=headers,json=request)
    job=finish(manager,result.json['id'])
    assert calls == [('chosen','chia',HOST+'/browse?keyword=Demo')]
    first, second=job['groups']
    assert first['title']=='Demo' and first['versions'][0]['counts']=={'sub':10,'dub':9}
    assert first['versions'][0]['episodes_url']==HOST+'/watch/demo'
    assert 'episodes_url' not in second['versions'][0]
    with app.extensions['store'].connect() as db:
        db.execute("UPDATE anime_sources SET enabled=0 WHERE id='chosen'")
    assert http.post('/api/anime/search',headers=headers,json=request).status_code == 400


def parse(driver, path, html, script, *args):
    driver.script('document.body.innerHTML=arguments[0]',html)
    return driver.script("const location={href:'https://chia-anime.su"+path+"',hostname:'chia-anime.su'};\n"+script,*args)


def test_chia_results_scoped_cards_no_duplicates_no_empty_false_positive(controls_driver):
    def card(title,slug,watch,sub,dub):
        return f'''<div class="flw-item"><div class="film-poster">
          <div class="tick ltr"><div class="tick-item tick-sub"><i></i>{sub}</div>
          <div class="tick-item tick-dub"><i></i>{dub}</div></div>
          <a href="{watch}" class="film-poster-ahref item-qtip" title=""></a></div>
          <div class="film-detail"><h3 class="film-name"><a href="/detail/{slug}" class="dynamic-name"
          title="{title}">{title}</a></h3></div></div>'''
    main=card('Bleach','bleach','/watch/bleach',366,366)
    film=card('Bleach Film','film','https://other.example.org/watch/film',1,0)
    other=card('Alternate title','alt','/watch/alt',1,2)
    grid='''<div id="main-content"><section class="block_area">
      <div class="block_area-header"><h2>Search results for: Bleach</h2></div>
      <div class="film_list-wrap">'''+film+main+main+other+'''</div></section>
      <section class="block_area"><h2>Featured</h2>'''+card('Bleach Extra','extra','/watch/extra',2,1)+'</section></div>'
    for profile in ('generic', 'chia'):
        result=parse(controls_driver, '/browse?keyword=Bleach',grid,RESULTS,profile,'Bleach','')
        item,movie,alias=result['results']
        assert item['title']=='Bleach' and item['counts']=={'sub':366,'dub':366}
        assert item['url']==HOST+'/detail/bleach' and item['episodes_url']==HOST+'/watch/bleach'
        assert item['languages']==['sub','dub'] and movie['languages']==['sub']
        assert 'episodes_url' not in movie and alias['title']=='Alternate title'
    empty=parse(controls_driver, '/browse?keyword=Beach','<main>No animes found.</main>',RESULTS,'chia','Beach','')
    assert empty['empty'] and not empty['results']


def test_chia_shared_episode_links_are_scoped_and_numeric(controls_driver):
    html='<div class="ss-list ss-list-min active">'+''.join(
        f'<a href="/watch/demo/ep-{n}" class="ssl-item ep-item" title="Episode {n}" data-number="{n}">{n}</a>'
        for n in [10,1,2,2])+'</div><a href="/watch/other/ep-3" title="Episode 3" class="ep-item">3</a>'
    result=parse(controls_driver,'/watch/demo/ep-1',html,LINKS,'all')
    assert [row['number'] for row in result['entries']]==[1,2,10]
    assert result['languages']==dict(dub=0,sub=0,unknown=3)
    assert not parse(controls_driver,'/watch/demo/ep-1',html,LINKS,'dub')['entries']


def test_mobile_chia_search_setup_results_and_auto_collection(anime_ui):
    driver,url,store=anime_ui
    saved(store,title='Sunset Ep 10')
    saved(store,title='Sunset Ep 2')
    driver.cdp('Emulation.setDeviceMetricsOverride',width=360,height=800,deviceScaleFactor=1,mobile=True)
    driver.call('/url',{'url':url+'#anime'})
    wait(driver,'document.querySelector("#anime-providers input")')
    driver.script("""
      $('#anime-source-settings').open=true;
      $('#anime-chia').click();
      $('#anime-source-url').value='https://chia-anime.su/browse?keyword=Beach';
      $('#anime-source-form').requestSubmit($('#anime-source-form button[type=submit]'));
    """)
    wait(driver,"$('#anime-source').options.length===5")
    driver.script("""
      $('#anime-source').value=[...$('#anime-source').options].find(o=>o.textContent==='Chia Anime').value;
      $('#anime-source').dispatchEvent(new Event('change'));
      $('#anime-query').value='Demo';
      $('#anime-form').requestSubmit();
    """)
    wait(driver,"$('#anime-status').textContent.includes('Finished')")
    assert driver.script("return $('#anime-source-status a').href")==HOST+'/browse?keyword=Demo'
    assert driver.script("return document.querySelectorAll('.anime-source-state').length")==1
    selected=driver.script("""
      const v=animeJob.groups[0].versions[0];
      v.episodes_url='https://chia-anime.su/watch/demo';
      v.counts={sub:8,dub:4};v.languages=['sub','dub'];
      $('#anime-language').value='dub';renderAnime();
      animeEpisodes=async (url,title,language)=>{window.choice=[url,language]};
      $('#anime-results button').click();
      return [window.choice,$('.anime-language').textContent,document.documentElement.scrollWidth];
    """)
    assert selected==[[HOST+'/watch/demo','all'],'Sub 8 · Dub 4',360]
    driver.script("$('#tab-library').click()")
    wait(driver,"$('.series-card .auto-badge')")
    driver.script("$('.series-card button').click()")
    wait(driver,"$('.series-management')")
    assert driver.script("return $('.job .source-badge').textContent")=='Episode 2'
    driver.script("""
      window.confirm=()=>true;
      $('.series-management').open=true;
      $('.series-management button[data-focus-key$=":ungroup"]').click();
    """)
    wait(driver,"!$('.series-card') && document.querySelectorAll('.job').length===2")
    assert len(store.list(singles=True))==2
