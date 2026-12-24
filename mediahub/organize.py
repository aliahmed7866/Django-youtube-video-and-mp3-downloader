"""Index completed single downloads and group reliably numbered episodes in SQLite."""
import json
from pathlib import PurePath
import re
import unicodedata
from urllib.parse import parse_qs, unquote, urlsplit
import uuid

# Require an explicit episode or part marker. Years, view counts and resolutions
# on their own are not episode numbers.
MARKER = re.compile(
    r'(?<!\w)(?:(?:season|s)\s*(?P<season>\d{1,3})[\s.:/-]*)?'
    r'(?P<type>episodes?|eps?|e|part|pt)[\s.#:/-]*(?P<number>\d{1,6}(?:\.\d{1,3})?)(?!\w)', re.I)
TRACK = re.compile(r'(?<!\w)(?:english\s+)?(?P<track>sub|dub)(?:bed|titled)?(?!\w)', re.I)
GENERIC = {'watch', 'online', 'anime', 'watch anime', 'watch online', 'episode', 'episodes',
           'series', 'video', 'videos', 'movie', 'media', 'play', 'download', 'stream', 'untitled'}
MAX_GROUP = 500


def normalize(text):
    return unicodedata.normalize('NFKC', text or '').replace('_', ' ').replace('-', ' ')


def path_hint(parsed):
    parts = [unquote(p) for p in parsed.path.split('/') if p]
    if not parts:
        return ''
    name = re.sub(r'\.(?:html?|mp[34]|mkv|webm)$', '', parts[-1], flags=re.I)
    if len(parts) > 1 and re.fullmatch(r'p-\d+(?:\.\d+)?-(sub|dub)', name, re.I):
        return parts[-2] + ' ep ' + name[2:]
    if len(parts) > 2 and parts[-2].lower() in ('episodes', 'episode', 'ep') and re.fullmatch(r'\d+(?:\.\d+)?', name):
        return parts[-3] + ' ep ' + name
    if len(parts) > 1 and MARKER.match(normalize(name)):
        return parts[-2] + ' ' + name
    params = parse_qs(parsed.query)
    for param in ('ep', 'episode'):
        values = params.get(param, [])
        if len(values) == 1 and re.fullmatch(r'\d+(?:\.\d+)?', values[0]):
            return name + ' ep ' + values[0]
    return name


def identify(row):
    try:
        parsed = urlsplit(row['url'])
        host = (parsed.hostname or '').removeprefix('www.')
    except ValueError:
        return None
    if not host:
        return None
    # Prefer the readable page title, then the saved filename, then a site slug.
    hints = [normalize(text) for text in (row['title'], PurePath(row['filename'] or '').stem, path_hint(parsed))]
    tracks = {m['track'].lower() for hint in hints for m in TRACK.finditer(hint)}
    if len(tracks) > 1:
        return None
    track = next(iter(tracks), '')
    names, numbers, seasons, types = [], set(), set(), set()
    for hint in hints:
        matches = list(MARKER.finditer(hint))
        if not matches:
            continue
        if len(matches) != 1:
            return None
        match = matches[0]
        numbers.add(float(match['number']))
        if match['season']:
            seasons.add(int(match['season']))
        types.add('Part' if match['type'].lower() in ('part', 'pt') else 'Episode')
        prefix = TRACK.sub(' ', hint[:match.start()])
        prefix = re.sub(r'^\s*(?:watch|download)\s+', '', prefix, flags=re.I)
        name = ' '.join(prefix.replace('.', ' ').split()).strip(' .:|/–—[]()#')
        if (len(name) >= 2 and name.casefold() not in GENERIC and any(c.isalpha() for c in name)
                and not re.fullmatch(r'(?:[a-f0-9]{10,}|\d+p)', name, re.I)):
            names.append(name)
    if not names or len(numbers) != 1 or len(seasons) > 1 or len(types) != 1:
        return None
    season = next(iter(seasons), None)
    label = types.pop()
    name = names[0]
    display = name if not name.islower() else name[:1].upper() + name[1:]
    if season is not None:
        display += f' · Season {season}'
    if track:
        display += ' · ' + track.title()
    key = json.dumps([host, row['kind'], name.casefold(), season, track, label], ensure_ascii=False)
    return key, numbers.pop(), display[:160], label


def organize(db, ident=None):
    """Run in the caller's write transaction. No file paths or watch flags change."""
    sql = """SELECT id, url, kind, title, filename FROM jobs
             WHERE batch_id='' AND status='complete' AND auto_key IS NULL"""
    rows = db.execute(sql + (' AND id=?' if ident else ''), (ident,) if ident else ()).fetchall()
    affected = {}
    for row in rows:
        match = identify(row)
        if match:
            key, number, name, label = match
            affected[key] = name, label
            db.execute('UPDATE jobs SET auto_key=?, auto_number=? WHERE id=?', (key, number, row['id']))
        else:
            db.execute("UPDATE jobs SET auto_key='' WHERE id=?", (row['id'],))
    for key, (name, label) in affected.items():
        group = db.execute('SELECT id FROM batches WHERE auto_key=?', (key,)).fetchone()
        batch = group['id'] if group else uuid.uuid4().hex
        candidates = db.execute("""SELECT id, batch_id, auto_number, position, created FROM jobs
            WHERE auto_key=? AND status='complete' AND batch_id IN ('', ?)
            ORDER BY auto_number, (batch_id<>'') DESC, created, id""", (key, batch))
        # Keep existing members first. Duplicate copies stay accessible as singles.
        unique = {}
        for row in candidates:
            unique.setdefault(row['auto_number'], row)
        if len(unique) < 2:
            continue
        capacity = MAX_GROUP - sum(bool(row['batch_id']) for row in unique.values())
        members = []
        for row in unique.values():
            if not row['batch_id']:
                if capacity <= 0:
                    continue
                capacity -= 1
            members.append(row)
        created = max(row['created'] for row in members)
        if group:
            db.execute('UPDATE batches SET created=? WHERE id=?', (created, batch))
        else:
            db.execute("INSERT INTO batches(id,name,created,fingerprint,auto_key) VALUES (?,?,?,'',?)",
                       (batch, name, created, key))
        db.executemany('UPDATE jobs SET batch_id=?, position=?, episode_label=? WHERE id=?',
                       ((batch, pos, f"{label} {str(row['auto_number']).removesuffix('.0')}", row['id'])
                        for pos, row in enumerate(members, 1) if pos != row['position'] or not row['batch_id']))
