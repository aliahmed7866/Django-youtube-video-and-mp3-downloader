"""Read episode links from one public series page in an isolated browser."""
import json
from pathlib import Path
import signal
import sys
import time
from urllib.parse import urlsplit

from .browser_probe import browser_tools, browser_session, network_sources, INSPECT, NEED_BROWSER
from .browser_network import public_proxy
from .diagnostics import emit
from .links import public_page

LINKS = Path(__file__).with_name('series_discover.js').read_text()


def discover(url, scratch, language='all'):
    if language not in ('all', 'sub', 'dub'):
        raise ValueError('Choose all languages, sub or dub.')
    public_page(url)
    binary, executable = browser_tools()
    if not binary or not executable:
        raise ValueError(NEED_BROWSER)
    with public_proxy(urlsplit(url).port) as proxy, browser_session(binary, executable, proxy, scratch) as driver:
        driver.stage = 'page'
        emit('page', 'Reading the series page; episode link discovery limit=35s.')
        driver.call('/url', {'url': url})
        deadline = time.monotonic() + 35
        last = None
        stable = time.monotonic()
        result = {'entries': []}
        sources, requests, denied = {}, {}, {}
        while time.monotonic() < deadline:
            network_sources(driver, sources, requests, denied)
            state = driver.script(INSPECT)
            if state['url'] in denied:
                raise ValueError(f'The series page refused access (HTTP {denied[state["url"]]}).')
            if state['locked'] or state['encrypted']:
                raise ValueError('This page requires access permission or uses DRM.')
            if state['challenge']:
                raise ValueError('The series page is showing browser verification or CAPTCHA.')
            if state['browserError']:
                raise ValueError('The series page could not load. Check the source link.')
            result = driver.script(LINKS, language)
            signature = tuple(entry['url'] for entry in result['entries'])
            if signature != last:
                last, stable = signature, time.monotonic()
                emit('page', f'Found {len(signature)} episode links on the current page.')
            if sum(result['languages'].values()) and state['ready'] == 'complete' and time.monotonic()-stable >= 3:
                break
            time.sleep(.5)
        if not result['entries']:
            if language != 'all' and sum(result.get('languages', {}).values()):
                raise ValueError(f'No explicitly labelled {language} episode links were found. Choose all languages to review unlabelled links, or try another source.')
            raise ValueError('No episode links found on this page. Open its episode list or paste the individual links. Buttons without page links and further pagination are not imported automatically.')
        for entry in result['entries']:
            public_page(entry['url'])
        return result


if __name__ == '__main__':
    def stop(*_):
        raise SystemExit(1)
    signal.signal(signal.SIGTERM, stop)
    try:
        print(json.dumps(discover(sys.argv[1], Path(sys.argv[2]), *sys.argv[3:4])), flush=True)
    except Exception as exc:
        emit('page', str(exc))
        print(json.dumps({'error': str(exc)}), flush=True)
        sys.exit(1)
