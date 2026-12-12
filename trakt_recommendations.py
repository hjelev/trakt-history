#!/usr/bin/env python3
"""
Trakt's personal recommendations, for the home page.

sync_user() saves what Trakt recommends to a user in
_data/trakt_recommendations.json. Trakt bases it on that account's history,
so it only works for a user who has logged in on the site.

Run by hand: python3 trakt_recommendations.py [username]
"""
import os
import sys

import requests

import trakt_oauth
import trakt_ratings

# More than the site shows: it leaves out watched titles, and the Stremio
# addon shows more of them
FETCH_LIMIT = 100


def _fetch(kind, access_token):
    """Recommended titles of one kind, best first. Raises on failure."""
    response = requests.get(
        f'{trakt_oauth.API_BASE}/recommendations/{kind}s',
        headers=trakt_oauth.build_headers(access_token),
        params={'limit': FETCH_LIMIT, 'extended': 'full,images'},
        timeout=30,
    )
    response.raise_for_status()
    titles = []
    for row in response.json():
        poster = ((row.get('images') or {}).get('poster') or [None])[0]
        if poster and not poster.startswith('http'):
            poster = f'https://{poster}'
        titles.append({
            'type': kind,
            'title': row.get('title'),
            'year': row.get('year'),
            'ids': row.get('ids') or {},
            'thumbnail': poster,
            'trailer': row.get('trailer'),
        })
    return titles


def data_path(username):
    return trakt_ratings._data_path(username, 'recommendations')


def load(username):
    """{'movies': [...], 'shows': [...]}, or {} before the first sync."""
    return trakt_ratings._read_json(data_path(username), {})


def sync_user(username):
    """Save the user's recommendations. On failure the last ones are kept."""
    token = trakt_oauth.get_valid_access_token(username)
    if not token:
        print(f'Recommendations: {username} has to log in on the site first')
        return False
    try:
        found = {f'{kind}s': _fetch(kind, token) for kind in ('movie', 'show')}
    except (requests.RequestException, ValueError, AttributeError, TypeError) as e:
        print(f'Warning: Recommendations for {username} not readable: {e}')
        return False
    trakt_ratings.write_json(data_path(username), found)
    print(f"Recommendations: {len(found['movies'])} movies and {len(found['shows'])} shows for {username}")
    return True


if __name__ == '__main__':
    sys.exit(0 if sync_user(sys.argv[1] if len(sys.argv) > 1 else os.getenv('PRIMARY_USER')) else 1)
