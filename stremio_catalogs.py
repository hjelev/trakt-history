#!/usr/bin/env python3
"""
Recommendation catalogs for the site's Stremio addon.

sync_user() builds a user's catalogs and saves them in
_data/stremio_catalogs[_<user>].json; the addon only reads that file, so
Stremio's requests never wait on Trakt or Claude. The scheduler calls it after
each history update, for users who have logged in on the site.

  - Recommended: Trakt's own picks (trakt_recommendations.py's file)
  - Because you watched X: Trakt's related titles for the latest watches
  - AI picks: themed lists from Claude, read from the user's history and
    ratings, at most once a day. Users can change what the lists are about
    on the site's /stremio page (save_instructions). Made with the Claude Code command line when
    it is installed and logged in (uses a Claude subscription, no API
    credits), otherwise with the API when ANTHROPIC_API_KEY is set.

Every title gets its IMDb rating, genres, description and cast from Cinemeta, looked up once per
title and kept in _data/stremio_details.json.

The catalogs reuse the site's Trakt app, so no other app takes a slot.

Run by hand: python3 stremio_catalogs.py [username] [--ai]
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests

import trakt_oauth
import trakt_ratings
import trakt_recommendations

DATA_DIR = trakt_oauth.DATA_DIR
KEYS_PATH = os.path.join(DATA_DIR, 'stremio_keys.json')
# IMDb rating and genres of every catalog title, shared by all users
DETAILS_PATH = os.path.join(DATA_DIR, 'stremio_details.json')

CINEMETA = 'https://v3-cinemeta.strem.io'
STREMIO_API = 'https://api.strem.io/api'
NUVIO_API = 'https://api.nuvio.tv'
# Nuvio's public anon key, the one its website sends with every request; the
# account's own login decides what can be read and changed
NUVIO_ANON_KEY = os.getenv('NUVIO_ANON_KEY') or (
    'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJyb2xlIjoiYW5vbiIsIml'
    'zcyI6InN1cGFiYXNlIiwiaWF0IjoxNzgxNTIxMzQ2LCJleHAiOjE5MzkyMDEzNDZ9.tmQaj682pwzehpqlgCDMnySOqiUvpgRbrE43T4VJpDI')
POSTER = 'https://images.metahub.space/poster/medium/{}/img'

SEED_MOVIES = 3          # "Because you watched" rows for movies...
SEED_SHOWS = 2           # ...and for shows
RELATED_LIMIT = 40
RELATED_MAX_AGE = 12 * 3600
AI_MAX_AGE = 24 * 3600
AI_PICKS = 50
AI_MODEL = os.getenv('AI_MODEL', 'claude-opus-5-5')
# Cinemeta lookups of the AI picks run this many at a time
CINEMETA_WORKERS = 8
# Ratings move slowly: look a title up again after this long
DETAILS_MAX_AGE = 14 * 24 * 3600
DESCRIPTION_MAX = 1000
CAST_MAX = 5
# Pause between Trakt calls: the Pi shares the app's rate limit with the updater
TRAKT_PAUSE = 1.0


# --- Addon keys: the secret part of each user's addon URL -------------------

def _keys():
    return trakt_ratings._read_json(KEYS_PATH, {})


def addon_key(username):
    """The user's addon key, made on first use."""
    keys = _keys()
    if username not in keys:
        keys[username] = secrets.token_urlsafe(18)
        trakt_ratings.write_json(KEYS_PATH, keys)
        os.chmod(KEYS_PATH, 0o600)
    return keys[username]


def user_for_key(key):
    return next((u for u, k in _keys().items() if secrets.compare_digest(k, key or '')), None)


# --- What the user has seen --------------------------------------------------

def _raw(username):
    return trakt_ratings._read_json(trakt_ratings._data_path(username, 'raw'), [])


def _media(entry):
    """(stremio type, the movie or show dict) of a raw history entry."""
    if entry.get('type') == 'movie':
        return 'movie', entry.get('movie') or {}
    return 'series', entry.get('show') or {}


def watched_imdb(username):
    """IMDb ids of every movie and show in the user's history."""
    seen = set()
    for entry in _raw(username):
        imdb = (_media(entry)[1].get('ids') or {}).get('imdb')
        if imdb:
            seen.add(imdb)
    for it in trakt_ratings._read_json(trakt_ratings._data_path(username, 'history'), {}).get('items', []):
        if it.get('type') == 'movie' and (it.get('ids') or {}).get('imdb'):
            seen.add(it['ids']['imdb'])
    return seen


def _recent_titles(username):
    """Distinct watched titles, latest first: [(type, media dict, watched_at)]."""
    out, seen = [], set()
    raw = sorted(_raw(username), key=lambda e: e.get('watched_at') or '', reverse=True)
    for entry in raw:
        kind, media = _media(entry)
        tid = (media.get('ids') or {}).get('trakt')
        if tid and (kind, tid) not in seen:
            seen.add((kind, tid))
            out.append((kind, media, entry.get('watched_at')))
    return out


def _meta(kind, imdb, name, year=None):
    meta = {'id': imdb, 'type': kind, 'name': name, 'poster': POSTER.format(imdb)}
    if year:
        meta['releaseInfo'] = str(year)
    return meta


# --- Trakt: recommendations and related titles ------------------------------

def recommended(username):
    """Trakt's recommendations as {'movie': [meta], 'series': [meta]}, unwatched only."""
    seen = watched_imdb(username)
    found = trakt_recommendations.load(username)
    out = {}
    for kind, key in (('movie', 'movies'), ('series', 'shows')):
        out[kind] = [_meta(kind, t['ids']['imdb'], t.get('title'), t.get('year'))
                     for t in found.get(key) or []
                     if (t.get('ids') or {}).get('imdb') and t['ids']['imdb'] not in seen]
    return out


def _related(kind, trakt_id, access_token):
    path = 'movies' if kind == 'movie' else 'shows'
    response = requests.get(
        f'{trakt_oauth.API_BASE}/{path}/{trakt_id}/related',
        headers=trakt_oauth.build_headers(access_token),
        params={'limit': RELATED_LIMIT},
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def because_you_watched(username, access_token, seen):
    """A catalog per recently watched title, from Trakt's related titles."""
    catalogs = []
    recent = _recent_titles(username)
    for kind, wanted in (('movie', SEED_MOVIES), ('series', SEED_SHOWS)):
        seeds = [(m, w) for k, m, w in recent if k == kind][:wanted]
        for n, (media, _) in enumerate(seeds, 1):
            try:
                rows = _related(kind, media['ids']['trakt'], access_token)
            except (requests.RequestException, ValueError) as e:
                print(f'Warning: related titles for {media.get("title")} not readable: {e}')
                continue
            finally:
                time.sleep(TRAKT_PAUSE)
            metas = [_meta(kind, r['ids']['imdb'], r.get('title'), r.get('year'))
                     for r in rows
                     if (r.get('ids') or {}).get('imdb') and r['ids']['imdb'] not in seen]
            if metas:
                catalogs.append({
                    'id': f'byw-{kind}-{n}',
                    'type': kind,
                    'name': f'Because you watched {media.get("title")}',
                    'metas': metas,
                })
    return catalogs


# --- Claude: themed picks ----------------------------------------------------

AI_SCHEMA = {
    'type': 'object',
    'properties': {
        'lists': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'focus': {'type': 'string'},
                    'type': {'type': 'string', 'enum': ['movie', 'series']},
                    'name': {'type': 'string'},
                    'picks': {
                        'type': 'array',
                        'items': {
                            'type': 'object',
                            'properties': {
                                'title': {'type': 'string'},
                                'year': {'type': 'integer'},
                            },
                            'required': ['title', 'year'],
                            'additionalProperties': False,
                        },
                    },
                },
                'required': ['focus', 'type', 'name', 'picks'],
                'additionalProperties': False,
            },
        },
    },
    'required': ['lists'],
    'additionalProperties': False,
}


def _taste(username):
    """The user's history as prompt text: favourites, recent and all seen titles."""
    items = trakt_ratings._read_json(trakt_ratings._data_path(username, 'history'), {}).get('items', [])
    rated, seen_titles = {}, {}
    for it in items:
        if it.get('type') == 'episode':
            name = f"{(it.get('show') or {}).get('title') or it.get('title')} (series, {it.get('year')})"
        else:
            name = f"{it.get('title')} ({it.get('type')}, {it.get('year')})"
        seen_titles.setdefault(name, it.get('watched_at') or '')
        if it.get('rating'):
            rated[name] = max(rated.get(name, 0), it['rating'])
    by_date = sorted(seen_titles, key=seen_titles.get, reverse=True)
    # Trakt's love / like / meh / dislike / hate buttons save 10 / 8 / 6 / 4 / 2
    loved = [n for n, r in rated.items() if r >= 9]
    liked = [n for n, r in rated.items() if 7 <= r <= 8]
    disliked = [n for n, r in rated.items() if r <= 4]
    return (
        f"Loved (rated 9-10 out of 10):\n" + '\n'.join(loved[:60] or ['(none)']) +
        f"\n\nLiked (rated 7-8):\n" + '\n'.join(liked[:80] or ['(none)']) +
        f"\n\nDisliked (rated 4 or lower):\n" + '\n'.join(disliked[:30] or ['(none)']) +
        f"\n\nWatched most recently:\n" + '\n'.join(by_date[:40]) +
        f"\n\nEverything already watched (never suggest these):\n" + '\n'.join(sorted(seen_titles))
    )


AI_SYSTEM = (
    'You recommend movies or TV series to one person, based on what they '
    'watched and how they rated it. Suggest real, released titles only, '
    'with their original release year, and never anything they have '
    'already watched. Prefer titles they are unlikely to have heard of '
    'over the most obvious blockbusters.'
)


DEFAULT_INSTRUCTIONS = (
    'Make two movie lists (type "movie" only, no series), each with about '
    f'{AI_PICKS} picks and a short catalog name of at most 40 characters:\n'
    '- focus "theme": picks around one theme you see in this taste, named '
    'after that theme.\n'
    '- focus "loved": picks for someone who loved and liked exactly the '
    'titles rated 7-10 above, weighing the loved ones most; ignore the rest '
    'of the history except to avoid repeats. Name it after a few of those '
    'titles.'
)
INSTRUCTIONS_MAX = 4000
AI_MAX_LISTS = 8


def _prefs_path(username):
    return trakt_ratings._data_path(username, 'stremio_ai')


def instructions(username):
    """The user's own instructions for the AI lists, or the default ones."""
    saved = trakt_ratings._read_json(_prefs_path(username), {}).get('instructions')
    return saved or DEFAULT_INSTRUCTIONS


def save_instructions(username, text):
    """Keep the user's instructions (empty: back to the default) and make the
    next update rebuild the AI lists with them."""
    text = (text or '').replace('\r\n', '\n').strip()[:INSTRUCTIONS_MAX]
    if text == DEFAULT_INSTRUCTIONS.strip():
        text = ''
    trakt_ratings.write_json(_prefs_path(username), {
        'instructions': text,
        'updated': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    })
    saved = load(username)
    if saved:
        saved['ai_at'] = 0
        trakt_ratings.write_json(data_path(username), saved)


def _ai_request(username):
    return (
        f'{_taste(username)}\n\n'
        f'{instructions(username)}\n\n'
        'Make only the lists and types asked for above. Give every list a '
        '"focus": one or two lowercase words naming what it is about. '
        f'At most {AI_MAX_LISTS} lists.'
    )


def _ask_claude_api(username):
    """The picks from the Claude API: needs ANTHROPIC_API_KEY and API credits."""
    import anthropic  # optional dependency: only needed for this backend

    client = anthropic.Anthropic()
    response = client.beta.messages.create(
        model=AI_MODEL,
        max_tokens=16000,
        betas=['server-side-fallback-2026-07-01'],
        fallbacks='default',
        output_config={
            'effort': 'medium',
            'format': {'type': 'json_schema', 'schema': AI_SCHEMA},
        },
        system=AI_SYSTEM,
        messages=[{'role': 'user', 'content': _ai_request(username)}],
    )
    if response.stop_reason == 'refusal':
        raise RuntimeError('Claude declined the request')
    text = next(b.text for b in response.content if b.type == 'text')
    return json.loads(text)['lists']


def _ask_claude_code(username):
    """The picks from the Claude Code command line (claude -p), which runs on a
    Claude subscription's usage instead of API credits."""
    result = subprocess.run(
        [_claude_bin(), '-p',
         '--output-format', 'json',
         '--json-schema', json.dumps(AI_SCHEMA),
         '--append-system-prompt', AI_SYSTEM,
         '--model', AI_MODEL,
         '--tools', '',
         '--no-session-persistence'],
        input=_ai_request(username),
        capture_output=True, text=True, timeout=900,
        # Outside the project, so no project instructions are loaded
        cwd=tempfile.gettempdir(),
        # An API key would take precedence over the subscription login
        env={k: v for k, v in os.environ.items()
             if k not in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN')},
    )
    try:
        out = json.loads(result.stdout)
    except ValueError:
        raise RuntimeError(f'claude exited {result.returncode}: '
                           f'{(result.stderr or result.stdout).strip()[:300]}')
    if out.get('is_error') or not isinstance(out.get('structured_output'), dict):
        raise RuntimeError(f"claude failed: {str(out.get('result'))[:300]}")
    return out['structured_output']['lists']


def _claude_bin():
    # systemd services don't have ~/.local/bin, where the installer puts it
    return (os.getenv('CLAUDE_BIN') or shutil.which('claude')
            or os.path.expanduser('~/.local/bin/claude'))


def ai_backend():
    """'claude-code', 'api' or None. AI_BACKEND picks one; by default Claude Code
    when it is installed, since it costs no API credits."""
    wanted = os.getenv('AI_BACKEND', '').strip().lower()
    if wanted in ('off', 'none'):
        return None
    has_cli = os.path.exists(_claude_bin())
    if wanted == 'claude-code' or (not wanted and has_cli):
        return 'claude-code' if has_cli else None
    return 'api' if os.getenv('ANTHROPIC_API_KEY') else None


def _ask_claude(username):
    if ai_backend() == 'claude-code':
        return _ask_claude_code(username)
    return _ask_claude_api(username)


_local = threading.local()


def _cinemeta_session():
    """One session per thread, so each lookup thread reuses its connection."""
    if not hasattr(_local, 'session'):
        _local.session = requests.Session()
    return _local.session


def _cinemeta_find(kind, title, year):
    """IMDb id of a title by name and year, from Stremio's own catalog. A slash
    in the title (Frost/Nixon) is escaped too, or the search path breaks."""
    response = _cinemeta_session().get(
        f'{CINEMETA}/catalog/{kind}/top/search={requests.utils.quote(title, safe="")}.json',
        timeout=20,
    )
    response.raise_for_status()
    for meta in response.json().get('metas') or []:
        released = str(meta.get('releaseInfo') or '')[:4]
        if released.isdigit() and abs(int(released) - int(year)) <= 1:
            return meta.get('id'), meta.get('name')
    return None, None


def _slug(text):
    words = re.findall(r'[a-z0-9]+', (text or '').lower())
    return '-'.join(words)[:24] or 'theme'


def _lookup(kind, pick):
    try:
        return _cinemeta_find(kind, pick['title'], pick['year'])
    except (requests.RequestException, ValueError) as e:
        print(f'Warning: Cinemeta lookup of {pick["title"]} failed: {e}')
        return None, None


# --- IMDb rating and genres -------------------------------------------------

def _cinemeta_details(kind, imdb):
    """{'imdbRating', 'genres', 'description', 'cast', 'links'} of a title
    from its Cinemeta meta, which carries IMDb's ratings; Cinemeta's search
    results have none of them."""
    response = _cinemeta_session().get(f'{CINEMETA}/meta/{kind}/{imdb}.json', timeout=20)
    response.raise_for_status()
    meta = response.json().get('meta') or {}
    rating = str(meta.get('imdbRating') or '').strip()
    genres = meta.get('genres') or meta.get('genre') or []
    return {
        'imdbRating': rating if re.fullmatch(r'\d+(\.\d+)?', rating) else '',
        'genres': [g for g in genres if isinstance(g, str) and g][:6],
        'description': str(meta.get('description') or '').strip()[:DESCRIPTION_MAX],
        'cast': [c for c in meta.get('cast') or [] if isinstance(c, str) and c][:CAST_MAX],
        # Newer Stremio apps show the cast from these links, older ones from cast
        'links': [{'name': l['name'], 'category': 'Cast', 'url': l['url']}
                  for l in meta.get('links') or []
                  if isinstance(l, dict) and l.get('category') == 'Cast'
                  and l.get('name') and l.get('url')][:CAST_MAX],
    }


def _details_key(kind, imdb):
    return f'{kind}:{imdb}'


def fetch_details(cats):
    """Look up the titles of these catalogs that have no details yet, or old
    ones, and keep them in DETAILS_PATH. A failed lookup is tried next time."""
    details = trakt_ratings._read_json(DETAILS_PATH, {})
    now = time.time()
    wanted = {(m['type'], m['id']) for c in cats for m in c['metas']}
    # Entries saved before descriptions and cast were kept count as due too
    due = [w for w in wanted
           if 'cast' not in (details.get(_details_key(*w)) or {})
           or now - details[_details_key(*w)].get('at', 0) > DETAILS_MAX_AGE]
    if not due:
        return

    def look(job):
        try:
            return job, _cinemeta_details(*job)
        except (requests.RequestException, ValueError) as e:
            print(f'Warning: Cinemeta details of {job[1]} not readable: {e}')
            return job, None

    with ThreadPoolExecutor(CINEMETA_WORKERS) as pool:
        for job, found in pool.map(look, due):
            if found is not None:
                details[_details_key(*job)] = dict(found, at=now)
    trakt_ratings.write_json(DETAILS_PATH, details)
    print(f'Cinemeta: looked up {len(due)} titles')


def _with_details(cats):
    """The catalogs with each title's IMDb rating, genres, plot and cast,
    where known, as the imdbRating, genres, description, cast and links
    Stremio shows."""
    details = trakt_ratings._read_json(DETAILS_PATH, {})
    for cat in cats:
        metas = []
        for m in cat['metas']:
            found = details.get(_details_key(m['type'], m['id'])) or {}
            extra = {k: found[k] for k in ('imdbRating', 'genres', 'description', 'cast') if found.get(k)}
            links = _links(m, found)
            if links:
                extra['links'] = links
            metas.append(dict(m, **extra) if extra else m)
        cat['metas'] = metas
    return cats


def _links(meta, found):
    """The IMDb rating, genres and cast as Stremio links. A meta with links
    gets its rating, genres and cast from them alone in newer Stremio apps,
    which ignore imdbRating and genres then, so all three go in."""
    links = []
    if found.get('imdbRating'):
        links.append({'name': found['imdbRating'], 'category': 'imdb',
                      'url': f'https://imdb.com/title/{meta["id"]}'})
    manifest = requests.utils.quote(f'{CINEMETA}/manifest.json', safe='')
    for genre in found.get('genres') or []:
        links.append({'name': genre, 'category': 'Genres',
                      'url': f'stremio:///discover/{manifest}/{meta["type"]}/top'
                             f'?genre={requests.utils.quote(genre, safe="")}'})
    return links + list(found.get('links') or [])


def ai_picks(username, seen):
    lists = [lst for lst in _ask_claude(username)[:AI_MAX_LISTS]
             if lst['type'] in ('movie', 'series')]
    # Every pick of every list at once: one by one this took minutes on the Pi
    jobs = [(lst['type'], pick) for lst in lists for pick in lst['picks']]
    with ThreadPoolExecutor(CINEMETA_WORKERS) as pool:
        found = iter(list(pool.map(lambda job: _lookup(*job), jobs)))
    catalogs = []
    for lst in lists:
        kind = lst['type']
        metas, ids = [], set()
        for pick in lst['picks']:
            imdb, name = next(found)
            if imdb and imdb.startswith('tt') and imdb not in seen and imdb not in ids:
                ids.add(imdb)
                metas.append(_meta(kind, imdb, name, pick['year']))
        # The id comes from the focus, so a list keeps its place in Stremio
        # from one day to the next
        base = f"ai-{_slug(lst.get('focus'))}-{kind}"
        cid, n = base, 2
        while any(c['id'] == cid for c in catalogs):
            cid, n = f'{base}-{n}', n + 1
        if metas:
            catalogs.append({'id': cid, 'type': kind, 'name': f'AI: {lst["name"]}', 'metas': metas})
    # Stable order: the default themed lists first, movies before series;
    # other lists in the order Claude gave them
    order = ['ai-theme-movie', 'ai-theme-series', 'ai-loved-movie', 'ai-loved-series']
    return sorted(catalogs, key=lambda c: order.index(c['id']) if c['id'] in order else len(order))


# --- The saved catalogs ------------------------------------------------------

def data_path(username):
    return trakt_ratings._data_path(username, 'stremio_catalogs')


def load(username):
    return trakt_ratings._read_json(data_path(username), {})


def ai_enabled():
    return ai_backend() is not None


def sync_user(username, force_ai=False):
    """Refresh what is due. On failure a part keeps its last catalogs.
    Returns False when the user has to log in again, otherwise what happened:
    {'ai': True/False, or None when not tried, 'stremio': push_to_stremio's,
    'nuvio': push_to_nuvio's}."""
    token = trakt_oauth.get_valid_access_token(username)
    if not token:
        print(f'Stremio catalogs: {username} has to log in on the site first')
        return False
    saved = load(username)
    now = time.time()
    seen = watched_imdb(username)
    seeds = [m['ids']['trakt'] for _, m, _ in _recent_titles(username)[:20]]

    if (now - saved.get('related_at', 0) > RELATED_MAX_AGE
            or saved.get('related_seeds') != seeds):
        found = because_you_watched(username, token, seen)
        if found:
            saved.update(related=found, related_at=now, related_seeds=seeds)

    result = {'ai': None}
    if ai_enabled() and (force_ai or now - saved.get('ai_at', 0) > AI_MAX_AGE):
        result['ai'] = False
        try:
            found = ai_picks(username, seen)
        except Exception as e:  # any API, parsing or import problem: keep the old picks
            print(f'Warning: AI picks for {username} failed: {e}')
        else:
            if found:
                saved.update(ai=found, ai_at=now)
                result['ai'] = True

    saved['updated'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    trakt_ratings.write_json(data_path(username), saved)
    try:
        fetch_details(catalogs(username))
    except Exception as e:  # the catalogs still work without ratings and genres
        print(f'Warning: Cinemeta details for {username} failed: {e}')
    result['stremio'] = push_to_stremio(username, saved)
    result['nuvio'] = push_to_nuvio(username, saved)
    trakt_ratings.write_json(data_path(username), saved)
    print(f"Stremio catalogs for {username}: {len(saved.get('related') or [])} related, "
          f"{len(saved.get('ai') or [])} AI")
    return result


def manifest_url(username, fallback_origin='http://localhost:5000'):
    """The public URL of the user's addon. The site runs behind a proxy, so the
    origin comes from the login's redirect URI rather than from a request."""
    origin = urlsplit(trakt_oauth.REDIRECT_URI or fallback_origin)
    return f'{origin.scheme}://{origin.netloc}/stremio/{addon_key(username)}/manifest.json'


def manifest(username, cats):
    return {
        'id': f'net.trakt-history.{username.lower()}',
        'version': '1.0.0',
        'name': f'Trakt picks for {username}',
        'description': "Trakt's recommendations, titles related to what you watched "
                       'and AI picks, without anything you have seen.',
        'resources': ['catalog'],
        'types': ['movie', 'series'],
        'idPrefixes': ['tt'],
        'catalogs': [
            {'type': c['type'], 'id': c['id'], 'name': c['name'],
             'extra': [{'name': 'skip', 'isRequired': False}]}
            for c in cats if c['metas']
        ],
        'behaviorHints': {'configurable': False},
    }


def _stremio(method, auth_key, **body):
    response = requests.post(f'{STREMIO_API}/{method}', timeout=30, json={
        'type': method[0].upper() + method[1:], 'authKey': auth_key, **body})
    response.raise_for_status()
    data = response.json()
    if data.get('error') or 'result' not in data:
        raise RuntimeError(f"Stremio {method}: {data.get('error')}")
    return data['result']


def push_to_stremio(username, saved):
    """Put the addon's current manifest into the user's Stremio account, as a
    reinstall would, when its catalogs changed since the last push. Stremio
    keeps a copy of the manifest, so new catalogs and names don't show
    otherwise. Only for PRIMARY_USER, with STREMIO_AUTH_KEY set.
    Returns 'updated', 'installed', 'unchanged', 'failed', or None when off."""
    auth_key = os.getenv('STREMIO_AUTH_KEY')
    if not auth_key or username != os.getenv('PRIMARY_USER'):
        return None
    url = manifest_url(username)
    fresh = manifest(username, catalogs(username))
    signature = [[c['id'], c['name']] for c in fresh['catalogs']]
    if saved.get('pushed_catalogs') == signature:
        return 'unchanged'
    try:
        addons = _stremio('addonCollectionGet', auth_key, update=True)['addons']
        ours = next((a for a in addons if a.get('transportUrl') == url
                     or (a.get('manifest') or {}).get('id') == fresh['id']), None)
        if ours:  # in place, so it keeps its position among the addons
            ours.update(transportUrl=url, manifest=fresh)
        else:
            addons.append({'transportUrl': url, 'transportName': 'http', 'manifest': fresh,
                           'flags': {'official': False, 'protected': False}})
        _stremio('addonCollectionSet', auth_key, addons=addons)
    except (requests.RequestException, ValueError, RuntimeError, KeyError) as e:
        print(f'Warning: Stremio addon update for {username} failed: {e}')
        return 'failed'
    saved['pushed_catalogs'] = signature
    status = 'updated' if ours else 'installed'
    print(f"Stremio: {status} the addon with {len(signature)} catalogs")
    return status


def _nuvio(method, path, token=None, **kwargs):
    response = requests.request(method, f'{NUVIO_API}{path}', timeout=30, headers={
        'apikey': NUVIO_ANON_KEY, 'Authorization': f'Bearer {token or NUVIO_ANON_KEY}',
        'Prefer': 'return=representation'}, **kwargs)
    response.raise_for_status()
    return response.json() if response.content else None


def push_to_nuvio(username, saved):
    """Keep the addon installed and current in the user's Nuvio account, on
    every profile that has addons of its own. Nuvio keeps only the addon's URL
    and name; touching the row makes its apps load the manifest again. Only
    for PRIMARY_USER, with NUVIO_EMAIL and NUVIO_PASSWORD set.
    Returns 'updated', 'installed', 'unchanged', 'failed', or None when off."""
    email, password = os.getenv('NUVIO_EMAIL'), os.getenv('NUVIO_PASSWORD')
    if not email or not password or username != os.getenv('PRIMARY_USER'):
        return None
    url = manifest_url(username)
    fresh = manifest(username, catalogs(username))
    signature = [[c['id'], c['name']] for c in fresh['catalogs']]
    if saved.get('nuvio_pushed') == signature:
        return 'unchanged'
    now = datetime.now(timezone.utc).isoformat()
    status = 'updated'
    try:
        login = _nuvio('POST', '/auth/v1/token?grant_type=password',
                       json={'email': email, 'password': password})
        token, user = login['access_token'], login['user']['id']
        rows = _nuvio('GET', f'/rest/v1/addons?select=id,url,profile_id,sort_order'
                             f'&user_id=eq.{user}', token)
        profiles = sorted({r['profile_id'] for r in rows}) or [1]
        for profile in profiles:
            mine = [r for r in rows if r['profile_id'] == profile]
            ours = next((r for r in mine if r['url'] == url), None)
            if ours:
                _nuvio('PATCH', f"/rest/v1/addons?id=eq.{ours['id']}", token,
                       json={'name': fresh['name'], 'updated_at': now})
            else:
                status = 'installed'
                _nuvio('POST', '/rest/v1/addons', token, json=[{
                    'user_id': user, 'profile_id': profile, 'url': url,
                    'name': fresh['name'], 'enabled': True,
                    'sort_order': max((r['sort_order'] or 0 for r in mine), default=0) + 1}])
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        print(f'Warning: Nuvio addon update for {username} failed: {e}')
        return 'failed'
    saved['nuvio_pushed'] = signature
    print(f'Nuvio: {status} the addon on {len(profiles)} profile(s)')
    return status


def catalogs(username):
    """Every catalog of the user, as [{'id', 'type', 'name', 'metas'}], filtered
    against the current history so a title disappears once it is watched, and
    newest titles first."""
    seen = watched_imdb(username)
    recs = recommended(username)
    saved = load(username)
    out = [{'id': f'trakt-recs-{kind}', 'type': kind, 'metas': recs[kind],
            'name': 'Trakt Recommended'} for kind in ('movie', 'series')]
    for cat in (saved.get('related') or []) + (saved.get('ai') or []):
        out.append(dict(cat, metas=[m for m in cat['metas'] if m['id'] not in seen]))
    for cat in out:
        cat['metas'] = sorted(cat['metas'], key=_year, reverse=True)
    return _with_details(out)


def _year(meta):
    """A title's (first) release year, for newest-first catalogs; 0 when unknown.
    sorted() is stable, so titles of one year keep their order of relevance."""
    year = str(meta.get('releaseInfo') or '')[:4]
    return int(year) if year.isdigit() else 0


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    user = args[0] if args else os.getenv('PRIMARY_USER')
    ok = sync_user(user, force_ai='--ai' in sys.argv)
    print(f'Addon URL: {manifest_url(user)}')
    sys.exit(0 if ok else 1)
