#!/usr/bin/env python3
"""
Watch history from Trakt's official API.

Needs only TRAKT_CLIENT_ID for users whose profile is public; a user who has
logged in on the site is read with their own token.

Run by hand: python3 trakt_history.py <username>
"""
import sys
from urllib.parse import quote

import requests

import trakt_oauth

PAGE_SIZE = 250
MAX_PAGES = 400


class HistoryError(Exception):
    """The history could not be read completely."""


def _fetch(username, access_token, verbose=False):
    """Every history item. Raises requests.RequestException or HistoryError."""
    url = f"{trakt_oauth.API_BASE}/users/{quote(username, safe='')}/history"
    items = {}
    for page in range(1, MAX_PAGES + 1):
        response = requests.get(
            url,
            headers=trakt_oauth.build_headers(access_token),
            params={'page': page, 'limit': PAGE_SIZE, 'extended': 'full,images'},
            timeout=30,
        )
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list):
            raise HistoryError('unexpected answer from Trakt')
        before = len(items)
        for row in rows:
            items[row['id']] = row
        if verbose:
            print(f'    page {page}: {len(items)} items so far...')
        # Trakt's page-count headers can be placeholders; read until a page
        # brings nothing new
        if not rows or len(items) == before:
            return list(items.values())
    raise HistoryError(f'more than {MAX_PAGES} pages of history')


def get_history(username, verbose=False):
    """All history items for username, newest first: dicts with id, watched_at,
    type, and movie or episode+show. Raises HistoryError."""
    if not trakt_oauth.CLIENT_ID:
        raise HistoryError('TRAKT_CLIENT_ID is not set')
    token = trakt_oauth.get_valid_access_token(username)
    error = None
    for access_token in ([token, None] if token else [None]):
        try:
            return _fetch(username, access_token, verbose)
        except (requests.RequestException, ValueError, HistoryError) as e:
            how = 'with login' if access_token else 'as public profile'
            print(f'Warning: History for {username} not readable {how}: {e}')
            error = e
    raise HistoryError(str(error))


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Usage: trakt_history.py <username>')
    history = get_history(sys.argv[1], verbose=True)
    print(f'Fetched {len(history)} history items for {sys.argv[1]}')
