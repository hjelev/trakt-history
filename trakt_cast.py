#!/usr/bin/env python3
"""
Cast names from Trakt's official API, for history items that have none yet.

Results are cached in _data/cast_cache.json. Failed or empty lookups are not
cached, so the next update tries them again.
"""
import os
import time

import requests

import trakt_oauth
import trakt_ratings

CACHE_PATH = os.path.join(trakt_oauth.DATA_DIR, 'cast_cache.json')
CAST_LIMIT = 5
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
        trakt_id = (item.get('ids') or {}).get('trakt')
        kind = 'movie'
        if item.get('type') == 'episode':
            kind, trakt_id = 'show', show_of_episode.get(trakt_id)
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
