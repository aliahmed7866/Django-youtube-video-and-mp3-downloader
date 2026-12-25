"""Search a configured public site using its public search page."""
import json
from pathlib import Path
import signal
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .browser_probe import browser_tools, browser_session, network_sources, INSPECT, NEED_BROWSER
from .browser_network import public_proxy
from .diagnostics import emit
from .links import public_page

RESULTS = Path(__file__).with_name('anime_results.js').read_text()


def read_results(driver, page, profile, query, language, denied):
    """Check access and the current origin before reading the rendered cards."""
    state = driver.script(INSPECT)
    current = state['url']
    if current in denied:
        raise ValueError(f'Search page refused the request (HTTP {denied[current]}).')
    if state['browserError']:
        raise ValueError('Search page could not load. See Diagnostics for connection details.')
    if current in ('about:blank', ''):
        return None
    address = urlsplit(current)
    host = urlsplit(page).hostname
    if address.hostname not in (host, 'www.' + host, host.removeprefix('www.')):
        raise ValueError('Search redirected to another domain. Update this source address.')
    if state['challenge'] or state['locked']:
        raise ValueError('Search requires browser verification or account access.')
    if state['ready'] == 'loading':
        return None
    if language and dict(parse_qsl(address.query)).get('tr') != language:
        return None
    return driver.script(RESULTS, profile, query, language)


def search(url, profile, query, scratch):
    public_page(url)
    binary, executable = browser_tools()
    if not binary or not executable:
        raise ValueError(NEED_BROWSER)
    results, notices = [], []
    with public_proxy(urlsplit(url).port) as proxy, browser_session(binary, executable, proxy, scratch) as driver:
        # AllManga exposes separate public sub/dub catalog searches via tr.
        for language in (('sub', 'dub') if profile == 'allmanga' else ('',)):
            page = url
            if language:
                parts = urlsplit(url)
                params = [(k,v) for k,v in parse_qsl(parts.query) if k != 'tr'] + [('tr',language)]
                page = urlunsplit(parts._replace(query=urlencode(params)))
            try:
                emit('page', f'Searching {page}; language={language or "source labels"}; page limit=18s.')
                driver.stage = 'page'
                driver.call('/url', {'url':page})
                deadline, stable, last = time.monotonic()+18, time.monotonic(), None
                sources, requests, denied = {}, {}, {}
                found = None
                submitted = False
                read_errors = 0
                while time.monotonic() < deadline:
                    network_sources(driver, sources, requests, denied, all_document_errors=True)
                    try:
                        found = read_results(driver, page, profile, query, language, denied)
                    except RuntimeError as exc:
                        # A page replacement can invalidate a read between the two
                        # WebDriver calls. Never replay navigation or a form submit.
                        if str(exc) not in ('javascript error', 'stale element reference'):
                            raise
                        read_errors += 1
                        if read_errors >= 3:
                            raise ValueError('Could not read the search page after three attempts. '
                                             'Try again or check the latest search log in Diagnostics.') from exc
                        emit('page', 'Search page changed while loading. Reading it again.')
                        found = None
                    if found is None or found['ready'] == 'loading':
                        last = None
                        found = None
                        time.sleep(.25)
                        continue
                    read_errors = 0
                    if (profile == 'generic' and not submitted and found['ready'] == 'complete'
                            and not found['results'] and not found['empty'] and not found['failure']):
                        field = driver.script('''return [...document.querySelectorAll('input[type="search"],input[name="q"],input[name="query"],input[placeholder*="search" i]')]
                            .find(el=>!el.disabled && el.getClientRects().length && el.value.trim()!==arguments[0] &&
                            !el.closest('form')?.querySelector('input[type="password"]')) || null''', query)
                        submitted = True
                        if field:
                            ident = field['element-6066-11e4-a52e-4f735466cecf']
                            driver.call(f'/element/{ident}/clear', {})
                            driver.call(f'/element/{ident}/value', {'text':query})
                            # Explicit same-site GET forms can be followed through
                            # WebDriver without weakening the navigation guard.
                            target = driver.script('''const form=arguments[0].form;
                                if (!form || !form.getAttribute('action') || form.method.toLowerCase()!=='get' ||
                                    (form.target && form.target!=='_self')) return null;
                                const url=new URL(form.action,location.href);
                                if(url.origin!==location.origin)return null;
                                url.search=new URLSearchParams(new FormData(form));return url.href;''', field)
                            if target:
                                driver.call('/url', {'url':public_page(target)})
                            else:
                                driver.call(f'/element/{ident}/value', {'text':'\ue007'})
                            emit('page', 'Submitted the visible site search field.')
                            found = None
                            continue
                    if found['failure']:
                        raise ValueError('The source reports that its search is unavailable.')
                    signature = (found['empty'], json.dumps(found['results'], sort_keys=True))
                    if signature != last:
                        stable, last = time.monotonic(), signature
                    if (found['results'] or found['empty']) and found['ready'] == 'complete' and time.monotonic()-stable >= 2:
                        break
                    time.sleep(.4)
                if not found or not (found['results'] or found['empty']):
                    notices.append(f'{language.title()+": " if language else ""}no readable results appeared within 18 seconds. Try the source directly.')
                elif found['truncated']:
                    notices.append('Showing the first 40 matches. Refine the title for more precise results.')
                if found:
                    results.extend(found['results'])
                emit('page', f'Search found {len(found["results"]) if found else 0} matching cards; language={language or "source labels"}.')
            except Exception as exc:
                if profile != 'allmanga':
                    raise
                notices.append(f'{language.title()}: {exc}')
                emit('page', f'{language.title()} catalog failed: {exc}')
    if not results and notices:
        raise ValueError(' '.join(notices))
    return {'results':results[:80], 'notice':' '.join(notices)}


def search_page(url, profile, query, scratch):
    if profile == 'chia':
        from .chia_search import read_catalog
        emit('page', 'Reading the Chia Anime search grid.')
        result = read_catalog(url)
        if result is not None:
            emit('page', f"Read {len(result['results'])} search cards without launching Chromium.")
            return result
        emit('page', 'Search grid needs a rendered page.')
    return search(url, profile, query, scratch)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        print(json.dumps(search_page(sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4]))))
    except Exception as exc:
        emit('page', str(exc))
        print(json.dumps({'error':str(exc)}))
        sys.exit(1)
