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
    driver.call('/url', {'url':url})
    wait(driver, 'typeof searchAnime === "function" && document.querySelector("#anime-providers input")')
    assert driver.script('return !document.querySelector("#view-discover").hidden && document.querySelector("#view-add").hidden')
    driver.script('document.querySelector("#anime-query").value="Demo";document.querySelector("#anime-language").value="dub";document.querySelector("#anime-form").requestSubmit()')
    wait(driver, 'document.querySelector("#anime-status").textContent.includes("Finished")')
    driver.script('document.querySelector("#anime-results button").click()')
    wait(driver, '!document.querySelector("#series-preview").hidden')
    assert driver.script('return !document.querySelector("#view-add").hidden && document.querySelector("#view-discover").hidden')
    assert driver.script('return !document.querySelector("#series-link-options").open')
    assert driver.script('return document.querySelector("#series-language").value') == 'dub'
    driver.script('document.querySelector("#series-quality").value="1080";document.querySelector("#series-quality").dispatchEvent(new Event("change"))')
    assert driver.script('return document.querySelector("#quality").value') == '1080'
    driver.script('document.querySelector("#back-to-search").click()')
    assert driver.script('return !document.querySelector("#view-discover").hidden && document.querySelector("#anime-query").value==="Demo"')
    driver.script('document.querySelector("#tab-add").click();document.querySelector("#queue-series").click()')
    wait(driver, '!document.querySelector("#view-library").hidden && document.querySelectorAll("#jobs article").length===2')
    assert all(job['quality'] == '1080' for job in store.list())
    assert driver.script('return document.querySelector("#library-message").textContent').startswith('2 episodes queued')
    assert driver.script('return document.querySelector("#library-active").textContent') == '2'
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
    wait(driver, 'document.querySelectorAll("#jobs article").length===5')
    assert driver.script('return document.querySelector("#tab-library").getAttribute("aria-selected")') == 'true'
    assert driver.script('return document.querySelector("#library-ready").textContent') == '1'
    assert driver.script('return document.querySelector("#library-failed").textContent') == '1'
    driver.script('document.querySelector("#jobs").scrollIntoView();document.querySelector("#tab-discover").click()')
    assert driver.script('return document.querySelector("#view-discover h1").getBoundingClientRect().top >= document.querySelector(".app-tabs").getBoundingClientRect().bottom')
    driver.script('document.querySelector("#tab-library").click()')
    driver.script('document.querySelector("#tab-library").dispatchEvent(new KeyboardEvent("keydown",{key:"ArrowLeft",bubbles:true}))')
    assert driver.script('return !document.querySelector("#view-discover").hidden && document.activeElement.id==="tab-discover"')
    driver.script('document.querySelector("#tab-discover").dispatchEvent(new KeyboardEvent("keydown",{key:"End",bubbles:true}))')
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
