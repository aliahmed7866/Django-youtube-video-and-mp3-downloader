"""Responsive layout checks against rendered controls, including transient states."""
from test_anime import anime_ui
from test_anime_ui import wait
from test_vlc import batch, saved


def viewport(driver, width):
    driver.cdp('Emulation.setDeviceMetricsOverride', width=width, height=800,
               deviceScaleFactor=1, mobile=width < 800)


def check_row(driver, selector, count):
    boxes = driver.script('''
        return Array.from(document.querySelectorAll(arguments[0]), el => {
            const {top, bottom, left, right} = el.getBoundingClientRect();
            return {top, bottom, left, right};
        });
    ''', selector)
    assert len(boxes) == count, selector
    for index, box in enumerate(boxes):
        assert box['bottom'] - box['top'] >= 44, (selector, box)
        for edge in ('top', 'bottom'):
            assert abs(box[edge] - boxes[0][edge]) <= 1, (selector, boxes)
        if index:
            assert box['left'] > boxes[index - 1]['right'], (selector, boxes)


def test_download_range_and_search_controls_fit_their_rows(anime_ui):
    driver, url, _ = anime_ui
    viewport(driver, 360)
    driver.call('/url', {'url': url + '#download'})
    wait(driver, 'typeof showView === "function" && $("#anime-providers input")')
    driver.script(r'''
        $('#series-import').open = true;
        $('#series-text').value = 'https://example.org/a\nhttps://example.org/b';
        $('#preview-series').click();
    ''')
    wait(driver, '!$("#series-preview").hidden')
    for width in (320, 360, 701, 1180):
        viewport(driver, width)
        check_row(driver, '.app-tabs button, .editor-nav', 4)
        check_row(driver, '#url, #paste', 2)
        check_row(driver, '.options .choice', 2)
        check_row(driver, '#episode-from, #episode-to', 2)
        if width >= 701:
            check_row(driver, '#quality, #submit', 2)
            check_row(driver, '#series-page, #discover-series', 2)
        assert driver.script('return document.documentElement.scrollWidth <= innerWidth')

    # The Cancel control is visible only during search. It used to extend
    # beyond the right edge of the search panel between 651 and 760 px.
    driver.script("$('#series-preview').scrollIntoView(); $('#tab-discover').click(); animeRunning(true)")
    assert driver.script('''return $('.express').getBoundingClientRect().top >=
                                    $('.app-navigation').getBoundingClientRect().bottom''')
    for width in (320, 701, 760, 1024):
        viewport(driver, width)
        check_row(driver, '#anime-query, #anime-submit', 2)
        assert driver.script('''
            const row = document.querySelector('#anime-form .url-row');
            return row.scrollWidth <= row.clientWidth && !$('#anime-cancel').hidden;
        ''')


def test_library_actions_and_editor_at_phone_width(anime_ui):
    driver, url, store = anime_ui
    ident, jobs = batch(store)
    for job in jobs[:2]:
        saved(store, job)
    viewport(driver, 360)
    driver.call('/url', {'url': url + '#library/' + ident})
    wait(driver, 'document.querySelector(".series-management") && document.querySelector(".job-more")')
    driver.script("$('#library-toggle').click(); $('.job-more').open = true")
    check_row(driver, '#search, #library-toggle', 2)
    check_row(driver, '#media-filter, #source-filter', 2)
    check_row(driver, '.series-card > .actions > *', 2)
    check_row(driver, '#jobs .job:first-child > .actions > :is(a, button)', 2)
    assert driver.script('return $(".job-more summary").offsetHeight >= 44')
    assert driver.script('return document.documentElement.scrollWidth <= innerWidth')

    viewport(driver, 320)
    driver.call('/url', {'url': url + '/editor'})
    wait(driver, 'document.querySelector(".track-lane")')
    check_row(driver, '.file-button', 2)
    check_row(driver, '#undo, #redo, #split', 3)
    # A wider system font may wrap the longest action onto a second line.
    driver.script("document.getElementById('split').style.fontSize = '17px'")
    check_row(driver, '#undo, #redo, #split', 3)
    assert driver.script('''
        const rect = id => document.getElementById(id).getBoundingClientRect();
        return rect('profile').bottom < rect('shape').top && document.documentElement.scrollWidth <= innerWidth;
    ''')
