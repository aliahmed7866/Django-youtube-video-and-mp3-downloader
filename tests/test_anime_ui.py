import time

from test_anime import anime_ui
from test_vlc import batch, saved


def wait(driver, expression):
    deadline = time.monotonic() + 8
    while not driver.script('return ' + expression):
        assert time.monotonic() < deadline, expression
        time.sleep(.05)


def test_mobile_search_review_quality_and_library_handoff(anime_ui):
    driver, url, store = anime_ui
    driver.cdp('Emulation.setDeviceMetricsOverride', width=360, height=800, deviceScaleFactor=1, mobile=True)
    driver.call('/url', {'url':url+'#anime'})
    wait(driver, 'typeof searchAnime === "function" && document.querySelector("#anime-providers input")')
    assert driver.script('return !document.querySelector("#view-discover").hidden && document.querySelector("#view-add").hidden')
    driver.script('document.querySelector("#anime-query").value="Demo";document.querySelector("#anime-language").value="dub";document.querySelector("#anime-form").requestSubmit()')
    wait(driver, 'document.querySelector("#anime-status").textContent.includes("Finished")')
    driver.script('document.querySelector("#anime-results button").click()')
    wait(driver, '!document.querySelector("#series-preview").hidden')
    assert driver.script('return !document.querySelector("#view-add").hidden && document.querySelector("#view-discover").hidden')
    assert driver.script('return !document.querySelector("#series-link-options").open')
    assert driver.script('return !document.querySelector("#back-to-search").hidden && location.hash==="#download"')
    assert driver.script('return document.querySelector("#series-browser").checked')
    assert driver.script('return document.querySelector("#series-language").value') == 'dub'
    # Finding episodes again on the same source must retain its language choice.
    driver.script('document.querySelector("#series-link-options").open=true;document.querySelector("#discover-series").click()')
    wait(driver, '!document.querySelector("#series-preview").hidden')
    assert driver.script('return document.querySelector("#series-language").value') == 'dub'
    assert driver.script('return !document.querySelector("#back-to-search").hidden')
    driver.script('document.querySelector("#series-quality").value="1080";document.querySelector("#series-quality").dispatchEvent(new Event("change"))')
    assert driver.script('return document.querySelector("#quality").value') == '1080'
    driver.script('document.querySelector("#back-to-search").click()')
    assert driver.script('return !document.querySelector("#view-discover").hidden && document.querySelector("#anime-query").value==="Demo"')
    assert driver.script('return location.hash') == '#anime'
    driver.script('document.querySelector("#tab-add").click();document.querySelector("#queue-series").click()')
    wait(driver, '!document.querySelector("#view-library").hidden && document.querySelectorAll("#jobs article").length===2')
    assert all(job['quality'] == '1080' for job in store.list())
    assert all(job['mode'] == 'browser' for job in store.list())
    assert driver.script('return document.querySelector("#library-message").textContent').startswith('2 episodes queued')
    assert driver.script('return document.querySelector("#library-active").textContent') == '2'
    assert driver.script('return document.querySelector("#back-to-search").hidden')
    assert driver.script('return document.querySelector("#series-language").value') == 'all'
    assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    driver.call('/url', {'url':url})
    wait(driver, 'typeof showView === "function"')
    assert driver.script('return !document.querySelector("#view-library").hidden')


def test_library_filters_keyboard_navigation_and_failure_details(anime_ui):
    driver, url, store = anime_ui
    store.save_source('My source', 'https://media.example.org/series', 'browser')
    ident, jobs = batch(store)
    ready, _ = saved(store, jobs[0], title='Episode 1')
    store.update(jobs[1]['id'], status='failed', error='The player response was not a valid playlist. ' + 'Diagnostic detail. ' * 30)
    driver.call('/url', {'url':url+'#library'})
    wait(driver, 'document.querySelectorAll("#series-groups article").length===1')
    assert driver.script('return document.querySelectorAll("#jobs article").length') == 0
    assert driver.script('return document.querySelector("#tab-library").getAttribute("aria-selected")') == 'true'
    assert driver.script('return document.querySelector("#library-ready").textContent') == '1'
    assert driver.script('return document.querySelector("#library-failed").textContent') == '1'
    driver.script('document.querySelector("#jobs").scrollIntoView();document.querySelector("#tab-discover").click()')
    assert driver.script('return document.querySelector("#view-discover h1").getBoundingClientRect().top >= document.querySelector(".app-tabs").getBoundingClientRect().bottom')
    driver.script('document.querySelector("#tab-library").click()')
    driver.script('document.querySelector("#tab-library").dispatchEvent(new KeyboardEvent("keydown",{key:"ArrowLeft",bubbles:true}))')
    assert driver.script('return !document.querySelector("#view-add").hidden && document.activeElement.id==="tab-add"')
    driver.script('document.querySelector("#tab-add").dispatchEvent(new KeyboardEvent("keydown",{key:"End",bubbles:true}))')
    assert driver.script('return !document.querySelector("#view-discover").hidden && document.activeElement.id==="tab-discover"')
    driver.script('document.querySelector("#tab-discover").dispatchEvent(new KeyboardEvent("keydown",{key:"Home",bubbles:true}))')
    assert driver.script('return !document.querySelector("#view-add").hidden && document.activeElement.id==="tab-add"')
    driver.script('document.querySelector("#tab-library").click();document.querySelector("[data-library-filter=failed]").click()')
    wait(driver, 'document.querySelectorAll("#jobs article").length===1')
    assert driver.script('return document.querySelector(".collection-heading").getBoundingClientRect().top >= document.querySelector(".app-tabs").getBoundingClientRect().bottom')
    assert driver.script('return document.querySelector("#jobs article").dataset.status') == 'failed'
    assert driver.script('return document.querySelector("#jobs .job-error").textContent.length') <= 240
    assert driver.script(r'return !!document.querySelector("#jobs>.job>.actions>button[data-focus-key$=\":diagnostics\"]")')
    driver.script('document.querySelector("#jobs .job-more summary").focus();document.querySelector("#jobs .job-more summary").click()')
    wait(driver, f'openJobDetails.has("{jobs[1]["id"]}")')
    driver.script('previous="";render()')
    assert driver.script('return document.querySelector("#jobs .job-more").open')
    assert driver.script('return document.activeElement.tagName') == 'SUMMARY'
    assert driver.script('return document.querySelector("#jobs .failure-detail").textContent.length') > 240
    driver.call('/url', {'url':url+'#series-import'})
    wait(driver, 'typeof showView === "function"')
    assert driver.script('return !document.querySelector("#view-add").hidden && document.querySelector("#series-import").open')
    driver.call('/url', {'url':url+'#browser-playback'})
    wait(driver, 'typeof showView === "function"')
    assert driver.script('return document.querySelector("#app-tools").open && document.querySelector("#browser-playback").open')
    wait(driver, 'document.querySelector("#saved-sources button")')
    driver.script('document.querySelector("#series-import").open=false;document.querySelector("#series-link-options").open=false;document.querySelector("#saved-sources button").click()')
    assert driver.script('return !document.querySelector("#view-add").hidden && document.querySelector("#series-import").open && document.querySelector("#series-link-options").open')
    assert driver.script('return document.querySelector("#series-page").value') == 'https://media.example.org/series'
    assert driver.script('return document.querySelector("#series-browser").checked && document.querySelector("#browser-mode").checked')
    assert driver.script('return document.querySelector("#series-status").textContent').startswith('Using My source preferences.')
    assert driver.script('return document.activeElement.id') == 'series-page'
    assert driver.script('return document.querySelector("#back-to-search").hidden')
    driver.script('document.querySelector("#series-text").value="https://example.org/track-one\\nhttps://example.org/track-two";document.querySelector("#preview-series").click()')
    wait(driver, '!document.querySelector("#series-preview").hidden')
    assert driver.script('return document.querySelector("#episode-count").textContent') == '2 of 2 items selected'
    driver.script('document.querySelector("#series-name").value="Audio collection";document.querySelector("#queue-series").click()')
    wait(driver, 'document.querySelector("#library-message").textContent.startsWith("2 items queued")')


def test_general_default_audio_queue_shared_links_and_routes(anime_ui):
    driver, url, store = anime_ui
    driver.cdp('Emulation.setDeviceMetricsOverride', width=360, height=800, deviceScaleFactor=1, mobile=True)
    driver.call('/url', {'url':url})
    wait(driver, 'typeof showView === "function"')
    driver.script('localStorage.setItem("mediahub-view","discover");localStorage.removeItem("mediahub-view-v2")')
    driver.call('/url', {'url':url})
    wait(driver, 'typeof showView === "function"')
    assert driver.script('return !document.querySelector("#view-add").hidden && location.hash==="#download"')
    assert driver.script('return document.querySelector("#back-to-search").hidden && !document.querySelector("#download-options").open')
    assert driver.script('return !document.querySelector("#series-browser").checked && !document.querySelector("#browser-mode").checked')
    driver.script('document.querySelector("input[name=kind][value=audio]").click();document.querySelector("#quality").value="320";document.querySelector("#url").value="https://example.org/audio-source";document.querySelector("#download-form").requestSubmit()')
    wait(driver, '!document.querySelector("#view-library").hidden && document.querySelectorAll("#jobs article").length===1')
    assert [(job['kind'],job['quality']) for job in store.list()] == [('audio','320')]
    assert store.list()[0]['mode'] == 'auto'
    assert driver.script('return document.querySelector("#jobs h3").textContent').startswith('Audio from')
    driver.script('document.querySelector("#media-filter").value="audio";document.querySelector("#tab-add").click();document.querySelector("input[name=kind][value=video]").click();document.querySelector("#url").value="https://example.org/video-source";document.querySelector("#download-form").requestSubmit()')
    wait(driver, '!document.querySelector("#view-library").hidden && document.querySelectorAll("#jobs article").length===2')
    for kind, title in [('audio','Audio from'), ('video','Video from')]:
        driver.script(f'document.querySelector("#media-filter").value="{kind}";document.querySelector("#media-filter").dispatchEvent(new Event("change"))')
        assert driver.script('return document.querySelectorAll("#jobs article").length') == 1
        assert driver.script('return document.querySelector("#jobs h3").textContent').startswith(title)
    driver.script('document.querySelector("#search").value="missing title";document.querySelector("#search").dispatchEvent(new Event("input"))')
    assert driver.script('return !document.querySelector("#empty").hidden && !document.querySelector("#clear-filters").hidden')
    driver.script('document.querySelector("#clear-filters").click()')
    assert driver.script('return document.querySelector("#media-filter").value==="all" && document.querySelectorAll("#jobs article").length===2')
    assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    for path, panel, canonical in [('discover','discover','anime'), ('add','add','download'), ('anime','discover','anime'), ('download','add','download')]:
        driver.call('/url', {'url':url+'#'+path})
        wait(driver, 'typeof showView === "function"')
        assert driver.script(f'return !document.querySelector("#view-{panel}").hidden && location.hash==="#{canonical}"')
    driver.script('document.querySelector("#tab-discover").click()')
    driver.call('/url', {'url':url})
    wait(driver, 'typeof showView === "function"')
    assert driver.script('return !document.querySelector("#view-discover").hidden')
    driver.call('/url', {'url':url+'?url=https%3A%2F%2Fexample.org%2Fshared-video#anime'})
    wait(driver, 'typeof showView === "function"')
    assert driver.script('return !document.querySelector("#view-add").hidden && location.hash==="#download"')
    assert driver.script('return document.querySelector("#url").value') == 'https://example.org/shared-video'
    driver.script('document.querySelector("#tab-discover").click()')
    driver.call('/url', {'url':url+'?text=no-link-here#anime'})
    wait(driver, 'typeof showView === "function"')
    assert driver.script('return !document.querySelector("#view-add").hidden && !!document.querySelector("#message").textContent.trim()')
    assert driver.script(r'return [...document.querySelectorAll("a[href=\"/editor\"]")].some(a=>a.getBoundingClientRect().height>0)')
    driver.script(r'[...document.querySelectorAll("a[href=\"/editor\"]")].find(a=>a.getBoundingClientRect().height>0).click()')
    wait(driver, 'location.pathname === "/editor" && document.querySelector("#import-title")')
    assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    driver.script(r'document.querySelector("a[href=\"/#library\"]").click()')
    wait(driver, 'typeof showView === "function" && !document.querySelector("#view-library").hidden')


def test_saved_subtitle_status_and_vlc_help_are_clear(anime_ui):
    driver, url, store = anime_ui
    video, _ = saved(store, title='Subtitled video')
    saved(store, kind='audio', title='Audio track')
    driver.cdp('Emulation.setDeviceMetricsOverride', width=360, height=800, deviceScaleFactor=1, mobile=True)
    driver.call('/url', {'url':url+'#library'})
    wait(driver, 'document.querySelectorAll("#jobs article").length===2')
    cases = [
        ('included', '["en","ja"]', 'Subtitles included · English, Japanese', 'Choose an embedded subtitle track'),
        ('none', [], 'No separate subtitles found', 'already drawn into the picture'),
        ('partial', ['en'], 'Subtitles partly saved · English', 'Open Diagnostics'),
        ('unavailable', 'invalid-json', 'Subtitles could not be saved', 'Open Diagnostics'),
        ('unknown', None, '', 'Download it again'),
    ]
    for status, languages, summary, detail in cases:
        driver.script('Object.assign(jobs.find(job=>job.kind==="video"),arguments[0]);Object.assign(jobs.find(job=>job.kind==="audio"),{subtitle_status:"included",subtitle_languages:["en"]});previous="";render()',
                      dict(subtitle_status=status, subtitle_languages=languages, subtitle_count=2 if status=='included' else 0))
        assert driver.script('return document.querySelector(".subtitle-summary")?.textContent || ""') == summary
        assert detail in driver.script('return document.querySelector(".subtitle-detail").textContent')
        assert driver.script('return document.querySelectorAll(".subtitle-detail").length') == 1
        assert driver.script(r'return !!document.querySelector("button[data-focus-key$=\":download-again\"]")') == (status != 'included')
        if summary:
            assert driver.script('return document.querySelector(".subtitle-summary").classList.contains("job-error")') == (status in ('partial','unavailable'))
        assert driver.script('return document.documentElement.scrollWidth<=innerWidth')
    assert driver.script('''
      const job=jobs.find(j=>j.kind==="video");
      const mode=document.querySelector('#browser-mode');
      const cases=[job, {...job,url:'https://example.org/file.MP4?token=1'},
        {...job,url:'https://example.org/video.m3u8'}, {...job,url:'https://www.youtube.com/watch?v=abcdefghijk'},
        {...job,file_bytes:0}, {...job,mode:'browser'}].map(retryWithPlayer);
      mode.dataset.available='no'; cases.push(retryWithPlayer(job)); mode.dataset.available='yes';
      return cases;
    ''') == [True, False, False, False, False, False, False]
    driver.script('document.querySelector(".subtitle-detail").parentElement.open=true')
    assert driver.script(r'return document.querySelector("button[data-focus-key$=\":download-again\"]").textContent') == 'Download again with browser playback'
    driver.script(r'document.querySelector(".subtitle-detail").parentElement.querySelector("button[data-focus-key$=\":download-again\"]").click()')
    wait(driver, 'document.querySelectorAll("#jobs article").length===3')
    assert store.get(video['id'])['status'] == 'complete'
    queued = [job for job in store.list() if job['status']=='queued']
    assert len(queued)==1 and queued[0]['url']==video['url'] and queued[0]['quality']==video['quality']
    assert queued[0]['mode'] == 'browser'
    helper = driver.script('return [...document.querySelectorAll("#jobs a")].find(a=>a.textContent==="Subtitles in VLC").getAttribute("href")')
    assert helper == f'/vlc/jobs/{video["id"]}#vlc-subtitles'
    driver.script(r'document.querySelector(".subtitle-detail").parentElement.querySelector("a[href$=\"#vlc-subtitles\"]").click()')
    wait(driver, 'location.pathname.startsWith("/vlc/jobs/") && document.querySelector("#vlc-subtitles")')
    assert 'Download it again' in driver.script('return document.querySelector("#vlc-subtitles").textContent')
    assert 'does not guarantee' in driver.script('return document.querySelector("#vlc-subtitles").textContent')
