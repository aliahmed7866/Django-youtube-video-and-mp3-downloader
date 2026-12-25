"""Read the public Chia Anime search grid without a browser or player."""
from contextlib import closing
from html.parser import HTMLParser
from http.client import HTTPSConnection
import re
import socket
import ssl
from urllib.parse import parse_qs, urljoin, urlsplit

from .browser_network import dial_public
from .links import public_page

HOSTS = {'chia-anime.su', 'www.chia-anime.su'}
LIMIT = 2 * 1024 * 1024
VOID = set('area base br col embed hr img input link meta param source track wbr'.split())
IGNORE = set('script style template noscript aside footer header nav form iframe'.split())


def is_browse(url):
    parsed = urlsplit(public_page(url))
    return (parsed.scheme == 'https' and parsed.hostname in HOSTS and parsed.port in (None, 443)
            and parsed.path.rstrip('/') == '/browse' and 'keyword' in parse_qs(parsed.query))


class CatalogConnection(HTTPSConnection):
    def connect(self):
        # Keep the resolved-public-address rule and verify TLS for the original host.
        context = ssl.create_default_context()
        with dial_public(self.host, 443) as sock:
            self.sock = context.wrap_socket(sock, server_hostname=self.host)


def fetch_grid(url):
    for _ in range(3):
        if not is_browse(url):
            raise ValueError('Chia Anime redirected away from its public search page.')
        parsed = urlsplit(url)
        with closing(CatalogConnection(parsed.hostname, timeout=5)) as conn:
            conn.request('GET', parsed.path + '?' + parsed.query,
                         headers={'Accept': 'text/html', 'Accept-Encoding': 'identity', 'Connection': 'close'})
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, response.getheader('Location') or '')
                    continue
                if response.status != 200:
                    raise ValueError(f'Search page refused the request (HTTP {response.status}).')
                if (response.headers.get_content_type() != 'text/html'
                        or response.getheader('Content-Encoding', 'identity').lower() != 'identity'):
                    return None
                raw = response.read(LIMIT + 1)
                if len(raw) > LIMIT:
                    return None
                return url, raw.decode('utf-8', errors='replace')
    raise ValueError('Too many redirects on the Chia Anime search page.')


class Grid(HTMLParser):
    """Read only the named results block. Ignore sidebars, ads and suggestions."""
    def __init__(self, url):
        super().__init__()
        self.url = url
        self.stack = []
        self.block = self.card = None
        self.cards = {}
        self.empty = False
        self.blocked = False

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        attrs = dict(attrs)
        classes = set((attrs.get('class') or '').split())
        if len(self.stack) >= 100:
            raise ValueError('Chia Anime returned a page with too many nested elements.')
        skip = (tag in IGNORE or 'hidden' in attrs or 'data-ad' in attrs or 'advertisement' in classes
                or bool(self.stack and self.stack[-1][1]))
        field = ''
        if not skip:
            if 'block_area' in classes and self.block is None:
                self.block = {'search': False}
                field = 'block'
            elif (self.block is not None and self.card is None
                  and (tag in ('h1', 'h2') or 'block_area-header' in classes)):
                field = 'heading'
            elif self.block and self.block['search']:
                if 'flw-item' in classes and self.card is None:
                    self.card = {'counts': {}}
                    field = 'card'
                elif self.card is not None:
                    if tag == 'a' and attrs.get('href'):
                        field = self.anchor(attrs)
                    elif 'tick-sub' in classes or 'tick-dub' in classes:
                        field = 'sub' if 'tick-sub' in classes else 'dub'
        self.stack.append((tag, bool(skip), field, []))

    def anchor(self, attrs):
        try:
            link = urlsplit(public_page(urljoin(self.url, attrs['href'])))
        except ValueError:
            return ''
        if link.scheme != 'https' or link.hostname not in HOSTS or link.port not in (None, 443):
            return ''
        target = link._replace(fragment='').geturl()
        if re.fullmatch(r'/detail/[\w-]+/?', link.path):
            self.card.update(url=target, title=attrs.get('title') or attrs.get('aria-label') or '')
            return 'title'
        if re.fullmatch(r'/watch/[\w-]+/?', link.path):
            self.card['watch'] = target
        return ''

    def handle_data(self, data):
        if not self.stack or self.stack[-1][1]:
            return
        if re.search(r'verify (?:you are|you.re) human|checking your browser|complete the captcha|just a moment\.\.\.', data, re.I):
            self.blocked = True
        if self.block and self.block['search'] and self.card is None and re.search(
                r'\b(?:no (?:results|animes?|matches) found|nothing found)\b', data, re.I):
            self.empty = True
        for _, _, field, text in reversed(self.stack):
            if field:
                if field in ('heading', 'title', 'sub', 'dub'):
                    text.append(data)
                break

    def handle_endtag(self, tag):
        if not any(entry[0] == tag for entry in self.stack):
            return
        while self.stack:
            current, _, field, parts = self.stack.pop()
            text = ' '.join(''.join(parts).split())
            if field == 'block':
                self.block = None
            elif field == 'heading' and re.search(r'\bsearch results\b', text, re.I):
                self.block['search'] = True
            elif field == 'title':
                self.card['title'] = ' '.join(self.card['title'].split()) or text
            elif field in ('sub', 'dub') and re.fullmatch(r'[0-9]{1,5}', text) and int(text):
                self.card['counts'][field] = int(text)
            elif field == 'card':
                self.save_card()
                self.card = None
            if current == tag:
                break

    def save_card(self):
        card = self.card
        if not card.get('title') or not card.get('url') or len(card['url']) > 2000:
            return
        watch = card.pop('watch', None)
        if watch:
            detail, target = urlsplit(card['url']), urlsplit(watch)
            if (target.netloc == detail.netloc and len(watch) <= 2000
                    and target.path.rstrip('/') == detail.path.rstrip('/').replace('/detail/', '/watch/', 1)):
                card['episodes_url'] = watch
        card['title'] = card['title'][:200]
        card['languages'] = [t for t in ('sub', 'dub') if t in card['counts']]
        self.cards.setdefault(card['url'], card)


def read_catalog(url):
    if not is_browse(url):
        return None
    try:
        page = fetch_grid(url)
    except socket.gaierror as exc:
        raise ValueError('Failed to resolve the Chia Anime address. Check the connection in Termux.') from exc
    except ssl.SSLCertVerificationError as exc:
        raise ValueError('Could not verify the Chia Anime certificate.') from exc
    if page is None:
        return None
    address, html = page
    parser = Grid(address)
    parser.feed(html)
    parser.close()
    if parser.blocked:
        raise ValueError('Search requires browser verification or account access.')
    if not parser.cards and not parser.empty:
        return None  # A dynamic/unknown layout still needs the normal rendered reader.
    return {'results': list(parser.cards.values())[:40],
            'notice': 'Showing the first 40 matches. Refine the title for more precise results.' if len(parser.cards) > 40 else ''}
