#!/usr/bin/env python3
"""
Cast names and actor photos from Trakt's official API.

fill_missing() gives history items their cast, cached in _data/cast_cache.json.
fill_photos() collects the photo address of every actor in the history in
_data/actor_photos.json. Failed lookups are not cached, so the next update
tries them again.
"""
import os
import time

import requests

import trakt_oauth
import trakt_ratings

CACHE_PATH = os.path.join(trakt_oauth.DATA_DIR, 'cast_cache.json')
PHOTOS_PATH = os.path.join(trakt_oauth.DATA_DIR, 'actor_photos.json')
CAST_LIMIT = 5
# Photo lookups per update; the first few updates work through the backlog
MAX_PHOTO_LOOKUPS = 150
MAX_FAILURES_IN_A_ROW = 3
MAX_RETRY_AFTER = 60


def _get(path):
    response = requests.get(
        f'{trakt_oauth.API_BASE}/{path}',
        headers=trakt_oauth.build_headers(),
        timeout=20,
    )
    if response.status_code == 429:
        try:
            wait = int(response.headers.get('Retry-After', 10))
        except ValueError:
            wait = 10
        time.sleep(min(max(wait, 1), MAX_RETRY_AFTER))
        response = requests.get(response.url, headers=trakt_oauth.build_headers(), timeout=20)
    return response


def _fetch_cast(kind, trakt_id):
    """Top-billed names; [] if Trakt lists none. Raises on failure."""
    response = _get(f'{kind}s/{trakt_id}/people')
    if response.status_code == 404:
        return []
    response.raise_for_status()
    names = []
    for row in response.json().get('cast') or []:
        name = (row.get('person') or {}).get('name')
        if name and name not in names:
            names.append(name)
    return names[:CAST_LIMIT]


def _title_of(item, show_of_episode):
    """('movie'|'show', trakt id or None); an episode stands for its show."""
    trakt_id = (item.get('ids') or {}).get('trakt')
    if item.get('type') == 'episode':
        return 'show', show_of_episode.get(trakt_id)
    return 'movie', trakt_id


def fill_missing(items, show_of_episode):
    """Add 'cast' to every item lacking it; an episode gets its show's cast.
    show_of_episode maps episode to show Trakt ids. Returns items filled."""
    if not trakt_oauth.CLIENT_ID:
        print('Warning: Cast not fetched, TRAKT_CLIENT_ID is not set')
        return 0
    wanted = {}
    for item in items:
        if item.get('cast'):
            continue
        kind, trakt_id = _title_of(item, show_of_episode)
        if trakt_id:
            wanted.setdefault((kind, trakt_id), []).append(item)

    cache = trakt_ratings._read_json(CACHE_PATH, {})
    fetched = {}
    filled = failures = 0
    for (kind, trakt_id), targets in wanted.items():
        key = f'{kind}:{trakt_id}'
        cast = cache.get(key)
        if not cast:
            if failures >= MAX_FAILURES_IN_A_ROW:
                continue
            try:
                cast = _fetch_cast(kind, trakt_id)
                failures = 0
            except (requests.RequestException, ValueError, AttributeError) as e:
                failures += 1
                print(f'Warning: Cast for {key} not readable: {e}')
                if failures == MAX_FAILURES_IN_A_ROW:
                    print('Warning: Giving up on cast until the next update')
                continue
            if cast:
                fetched[key] = cast
        if cast:
            for item in targets:
                item['cast'] = cast
            filled += len(targets)

    if fetched:
        # Re-read: another update may have added to it meanwhile
        cache = trakt_ratings._read_json(CACHE_PATH, {})
        cache.update(fetched)
        trakt_ratings.write_json(CACHE_PATH, cache)
    return filled


def _fetch_photos(kind, trakt_id):
    """{lowercased name: photo url} for a title's cast. Raises on failure."""
    response = _get(f'{kind}s/{trakt_id}/people?extended=images')
    if response.status_code == 404:
        return {}
    response.raise_for_status()
    photos = {}
    for row in response.json().get('cast') or []:
        person = row.get('person') or {}
        shots = (person.get('images') or {}).get('headshot') or []
        if person.get('name') and shots and shots[0]:
            url = shots[0] if shots[0].startswith('http') else f'https://{shots[0]}'
            photos.setdefault(person['name'].lower(), url)
    return photos


def load_photos():
    """{'photos': {lowercased name: url}, 'done': [titles already looked up]}"""
    stored = trakt_ratings._read_json(PHOTOS_PATH, {})
    return {'photos': stored.get('photos') or {}, 'done': stored.get('done') or []}


def fill_photos(items, show_of_episode):
    """Look up photos for actors that have none yet. Returns photos added."""
    if not trakt_oauth.CLIENT_ID:
        return 0
    wanted = {}
    for item in items:
        kind, trakt_id = _title_of(item, show_of_episode)
        if trakt_id:
            names = {name.lower() for name in item.get('cast') or [] if name}
            wanted.setdefault((kind, trakt_id), set()).update(names)

    stored = load_photos()
    known, done = set(stored['photos']), set(stored['done'])
    found, looked_up = {}, []
    lookups = failures = 0
    for (kind, trakt_id), names in wanted.items():
        key = f'{kind}:{trakt_id}'
        names = names - known - set(found)
        if not names or key in done:
            continue
        if lookups >= MAX_PHOTO_LOOKUPS or failures >= MAX_FAILURES_IN_A_ROW:
            break
        lookups += 1
        try:
            photos = _fetch_photos(kind, trakt_id)
            failures = 0
        except (requests.RequestException, ValueError, AttributeError) as e:
            failures += 1
            print(f'Warning: Actor photos for {key} not readable: {e}')
            continue
        found.update((n, photos[n]) for n in names if n in photos)
        looked_up.append(key)

    if looked_up:
        # Re-read: another update may have added to it meanwhile
        stored = load_photos()
        stored['photos'].update(found)
        stored['done'] = sorted(set(stored['done']) | set(looked_up))
        trakt_ratings.write_json(PHOTOS_PATH, stored)
    return len(found)
