"""Bounded multi-source anime searches with incremental, reviewable results."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from urllib.parse import quote, unquote_plus, urlsplit
import uuid

from flask import jsonify, request

from .diagnostics import redact, stop_process
from .links import public_page
from .runtime import on_phone
from .transfer_policy import SEARCH_DELAYS, temporary_failure

DEFAULTS = [
    ('AnimePahe.ch', 'https://animepahe.ch/?s={query}', 'wordpress'),
    ('AllManga', 'https://allmanga.to/search-anime?query={query}', 'allmanga'),
    ('Miruro', 'https://www.miruro.cx/search?query={query}', 'generic'),
]
PROFILES = {'generic', 'wordpress', 'allmanga', 'chia'}


def chia_browse(template):
    parsed = urlsplit(template)
    return ((parsed.hostname or '').removeprefix('www.') == 'chia-anime.su'
            and parsed.path.rstrip('/') == '/browse')


def chia_template(template):
    """Allow a copied search address, changing only its one keyword value."""
    parsed = urlsplit(public_page(template))
    fields = parsed.query.split('&')
    indices = [i for i, field in enumerate(fields) if unquote_plus(field.partition('=')[0]) == 'keyword']
    if len(indices) != 1:
        raise ValueError('Use a Chia Anime browse address with one keyword parameter.')
    index = indices[0]
    value = fields[index].partition('=')[2]
    if ('{' in value or '}' in value) and value != '{query}':
        raise ValueError('Use {query} for the Chia Anime keyword.')
    fields[index] = 'keyword={query}'
    return parsed._replace(query='&'.join(fields)).geturl()


def validate_provider(data):
    if not isinstance(data, dict):
        raise ValueError('Expected source settings.')
    name, template, profile = data.get('name'), data.get('search_url'), data.get('profile', 'generic')
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError('Use a source name of 1–80 characters.')
    if isinstance(template, str) and len(template) <= 2000 and chia_browse(template):
        template = chia_template(template)
        profile = 'chia'
    if not isinstance(template, str) or len(template) > 2000 or template.count('{query}') != 1:
        raise ValueError('Search address must contain {query} exactly once.')
    parsed = urlsplit(public_page(template.replace('{query}', 'anime')))
    if '{query}' in urlsplit(template).netloc or parsed.fragment or re.search(r'[{}]', template.replace('{query}', '')):
        raise ValueError('Put {query} in the search path or query, not the hostname.')
    if profile not in PROFILES or type(data.get('enabled', True)) is not bool:
        raise ValueError('Choose a search layout and whether this source is enabled.')
    return dict(name=name.strip(), search_url=template, profile=profile, enabled=data.get('enabled', True))


def search_url(provider, query):
    return public_page(provider['search_url'].replace('{query}', quote(query, safe='')))


def title_key(title):
    # Do not fuzzy-merge sequels, seasons or alternate translations.
    title = re.sub(r'\s*[\[(](?:english\s+)?(?:sub(?:bed)?|dub(?:bed)?)[\])]\s*$', '', title, flags=re.I)
    title = unicodedata.normalize('NFKC', title).casefold()
    return re.sub(r'[^\w]+', ' ', title).strip()


def group_results(states, query=None):
    groups = {}
    for state in states:
        for item in state.get('results', []):
            key = title_key(item['title'])
            group = groups.setdefault(key, {'title': item['title'], 'versions': []})
            version = {**item, 'source_id': state['id'], 'source_name': state['name']}
            if not any((v['source_id'], v['url'], v['languages']) ==
                       (version['source_id'], version['url'], version['languages']) for v in group['versions']):
                group['versions'].append(version)
    if query:
        exact = title_key(query)
        return [groups[k] for k in sorted(groups, key=lambda k: k != exact)]
    return list(groups.values())


def clean_card(item, host, profile):
    """Keep invalid cards and mismatched episode links out of the queue."""
    if (not isinstance(item, dict) or not isinstance(item.get('title'), str)
            or not item['title'].strip() or not isinstance(item.get('url'), str)):
        return None
    try:
        url = public_page(item['url'])
        parsed = urlsplit(url)
        if parsed.hostname.removeprefix('www.') != host:
            return None
    except ValueError:
        return None
    languages = item.get('languages')
    languages = [lang for lang in ('sub', 'dub') if isinstance(languages, list) and lang in languages]
    card = dict(title=item['title'].strip()[:200], url=url, languages=languages)
    if profile == 'chia':
        counts = item.get('counts')
        if isinstance(counts, dict):
            card['counts'] = {lang: counts[lang] for lang in languages
                              if type(counts.get(lang)) is int and 0 < counts[lang] <= 99999}
        card['shared'] = True
        if isinstance(item.get('episodes_url'), str) and re.fullmatch('/detail/[^/]+/?', parsed.path):
            try:
                watch = urlsplit(public_page(item['episodes_url']))
                if (watch.scheme == parsed.scheme and watch.netloc == parsed.netloc and
                        watch.path.rstrip('/') == parsed.path.rstrip('/').replace('/detail/', '/watch/', 1)):
                    card['episodes_url'] = watch.geturl()
            except ValueError:
                pass
    return card


def run_provider(provider, query, root, cancelled):
    """A source gets its own disposable browser process and 70-second limit."""
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        from pathlib import Path
        directory = Path(tmp)
        log_path = root / f'anime-search-{provider["id"]}.log'
        with log_path.open('w') as log, (directory / 'result.json').open('w+') as output:
            with subprocess.Popen([sys.executable, '-m', 'mediahub.anime_probe',
                                   search_url(provider, query), provider['profile'], query, tmp],
                                  stdout=output, stderr=log, text=True, start_new_session=True) as process:
                deadline = time.monotonic() + 70
                while process.poll() is None:
                    if cancelled.wait(.2) or time.monotonic() >= deadline:
                        stop_process(process)
                        raise ValueError('Search cancelled.' if cancelled.is_set() else 'Source timed out after 70 seconds.')
                output.seek(0)
                try:
                    value = json.loads(output.read(256 * 1024))
                except (ValueError, TypeError):
                    raise ValueError('Source search could not finish. See its diagnostic log.') from None
                if process.returncode or 'error' in value:
                    raise ValueError(value.get('error', 'Source search failed.'))
                return value


class SearchManager:
    def __init__(self, root, runner=run_provider):
        self.root, self.runner = root, runner
        self.instance = uuid.uuid4().hex
        self.lock = threading.Lock()
        self.jobs, self.cache = OrderedDict(), OrderedDict()

    def start(self, query, providers, fresh=False, request_id=None):
        key = json.dumps([query.casefold(), providers], sort_keys=True)
        now = time.monotonic()
        with self.lock:
            # A dropped POST response may be retried after the original search
            # has already finished. Reuse even fresh or unsuccessful jobs.
            if request_id and request_id in self.jobs:
                prior = self.jobs[request_id]
                if prior.get('_request') != (key, fresh):
                    raise ValueError('Search settings changed. Search again.')
                return self._snapshot(prior)
            if any(not j['done'] for j in self.jobs.values()):
                raise ValueError('An anime search is running. Cancel it or wait for it to finish.')
            ident = request_id or uuid.uuid4().hex
            cached = self.cache.get(key)
            if cached and now - cached[0] < 600 and not fresh:
                job = copy.deepcopy(cached[1])
                job.update(id=ident, cached=True, query=query)
            else:
                job = dict(id=ident, query=query, cached=False, done=False, cancelled=False,
                           sources=[dict(id=p['id'], name=p['name'], url=search_url(p, query),
                                         status='waiting', message='', results=[]) for p in providers])
            if request_id:
                job['_request'] = (key, fresh)
            self.jobs[ident] = job
            while len(self.jobs) > 12:
                self.jobs.popitem(last=False)
            if job['done']:
                return self._snapshot(job)
            cancel = threading.Event()
            job['_cancel'] = cancel
            thread = threading.Thread(target=self._run, args=(job, providers, key, cancel), daemon=True, name='anime-search')
            thread.start()
            return self._snapshot(job)

    @staticmethod
    def _snapshot(job):
        value = copy.deepcopy({k:v for k,v in job.items() if not k.startswith('_')})
        value['groups'] = group_results(value['sources'], value['query'])
        return value

    def get(self, ident):
        with self.lock:
            return self._snapshot(self.jobs[ident]) if ident in self.jobs else None

    def cancel(self, ident):
        with self.lock:
            job = self.jobs.get(ident)
            if job and not job['done']:
                job['cancelled'] = True
                job['_cancel'].set()
            return bool(job)

    def _run(self, job, providers, key, cancelled):
        deadline = time.monotonic() + 210

        def one(index, provider):
            state = job['sources'][index]
            with self.lock:
                if cancelled.is_set():
                    state.update(status='cancelled', message='Search cancelled.')
                    return
                state['status'] = 'searching'
            try:
                for attempt in range(len(SEARCH_DELAYS) + 1):
                    try:
                        value = self.runner(provider, job['query'], self.root, cancelled)
                        break
                    except Exception as exc:
                        if (cancelled.is_set() or attempt == len(SEARCH_DELAYS) or not temporary_failure(exc)
                                or time.monotonic() + SEARCH_DELAYS[attempt] >= deadline):
                            raise
                        with self.lock:
                            state.update(status='retrying', retries=attempt+1, message=redact(str(exc))[:500])
                        if cancelled.wait(SEARCH_DELAYS[attempt]):
                            raise ValueError('Search cancelled.') from None
                        with self.lock:
                            if cancelled.is_set() or time.monotonic() >= deadline:
                                raise
                            state.update(status='searching', message='')
                items = []
                host = urlsplit(search_url(provider, job['query'])).hostname.removeprefix('www.')
                for item in value.get('results', [])[:80]:
                    card = clean_card(item, host, provider['profile'])
                    if card:
                        items.append(card)
                with self.lock:
                    state.update(status=('partial' if value.get('notice') else 'ok') if items else 'empty', results=items,
                                 message=value.get('notice', '')[:400] or ('' if items else 'No matching titles found.'))
            except Exception as exc:
                with self.lock:
                    state.update(status='cancelled' if cancelled.is_set() else 'error', message=redact(str(exc))[:500])

        try:
            with ThreadPoolExecutor(max_workers=1 if on_phone() else 2, thread_name_prefix='anime-source') as pool:
                futures = [pool.submit(one, i, provider) for i, provider in enumerate(providers)]
                try:
                    for future in as_completed(futures, timeout=max(1, deadline-time.monotonic())):
                        future.result()
                except TimeoutError:
                    cancelled.set()
                    with self.lock:
                        job['cancelled'] = True
                        job['notice'] = 'Search reached its 210-second limit. Results already found remain available.'
        finally:
            with self.lock:
                job['done'] = True
                job.pop('_cancel', None)
                # Failures are retried immediately, rather than cached as absent shows.
                if not job['cancelled'] and all(s['status'] in ('ok', 'empty') for s in job['sources']):
                    self.cache[key] = (time.monotonic(), self._snapshot(job))
                    while len(self.cache) > 20:
                        self.cache.popitem(last=False)


def install_anime(app, store):
    with store.connect() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS anime_sources (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, search_url TEXT NOT NULL,
            profile TEXT NOT NULL, enabled INTEGER NOT NULL)''')
        db.execute('BEGIN IMMEDIATE')
        if not db.execute("SELECT 1 FROM settings WHERE key='anime_sources_seeded'").fetchone():
            db.executemany('INSERT INTO anime_sources VALUES (?,?,?,?,1)',
                           [(uuid.uuid4().hex, *source) for source in DEFAULTS])
            db.execute("INSERT INTO settings VALUES ('anime_sources_seeded','1')")
    manager = SearchManager(store.root)
    app.extensions['anime_search'] = manager

    def providers():
        with store.connect() as db:
            rows = db.execute('SELECT * FROM anime_sources ORDER BY name COLLATE NOCASE')
            return [{**dict(row), 'enabled': bool(row['enabled']),
                     'profile': 'chia' if chia_browse(row['search_url']) else row['profile']} for row in rows]

    @app.get('/api/anime/sources', endpoint='anime_sources')
    def list_sources():
        return jsonify(sources=providers(), search_instance=manager.instance)

    @app.post('/api/anime/sources', endpoint='anime_source_save')
    @app.put('/api/anime/sources/<ident>', endpoint='anime_source_save')
    def save_source(ident=None):
        try:
            value = validate_provider(request.get_json(silent=True))
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if ident:
                    if not db.execute('SELECT 1 FROM anime_sources WHERE id=?', (ident,)).fetchone():
                        return jsonify(error='Source not found.'), 404
                    db.execute('UPDATE anime_sources SET name=?,search_url=?,profile=?,enabled=? WHERE id=?',
                               (*value.values(), ident))
                else:
                    if db.execute('SELECT count(*) FROM anime_sources').fetchone()[0] >= 12:
                        raise ValueError('Keep up to 12 search sources. Remove one before adding another.')
                    ident = uuid.uuid4().hex
                    db.execute('INSERT INTO anime_sources VALUES (?,?,?,?,?)', (ident, *value.values()))
            return jsonify(id=ident), 200
        except (ValueError, TypeError) as exc:
            return jsonify(error=str(exc)), 400

    @app.delete('/api/anime/sources/<ident>', endpoint='anime_source_remove')
    def remove_source(ident):
        with store.connect() as db:
            db.execute('DELETE FROM anime_sources WHERE id=?', (ident,))
        return '', 204

    @app.post('/api/anime/search', endpoint='anime_start')
    def start():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get('query'), str) or not 2 <= len(data['query'].strip()) <= 120:
            return jsonify(error='Enter an anime title of 2–120 characters.'), 400
        query = ' '.join(data['query'].split())
        if not any(char.isalnum() for char in query):
            return jsonify(error='Enter a title containing letters or numbers.'), 400
        if type(data.get('fresh', False)) is not bool:
            return jsonify(error='Choose whether to refresh this search.'), 400
        request_id = data.get('request_id')
        if request_id is not None:
            if not isinstance(request_id, str) or not re.fullmatch('[0-9a-f]{32}', request_id):
                return jsonify(error='Invalid search ID.'), 400
            if data.get('search_instance') != manager.instance:
                return jsonify(error='Media Hub restarted. Tap Search again.', restarted=True), 409
        selected = [p for p in providers() if p['enabled']]
        source_id = data.get('source_id', '')
        if source_id != '':
            selected = [p for p in selected if p['id'] == source_id]
            if not selected:
                return jsonify(error='Choose an enabled search source.'), 400
        if not selected:
            return jsonify(error='Enable at least one search source below.'), 400
        try:
            return jsonify(manager.start(query, selected, data.get('fresh', False), request_id)), 202
        except ValueError as exc:
            return jsonify(error=str(exc)), 409

    @app.get('/api/anime/search/<ident>', endpoint='anime_progress')
    def progress(ident):
        result = manager.get(ident)
        return jsonify(result) if result else (jsonify(error='Search expired. Search again.'), 404)

    @app.post('/api/anime/search/<ident>/cancel', endpoint='anime_cancel')
    def cancel(ident):
        return jsonify(ok=manager.cancel(ident))
