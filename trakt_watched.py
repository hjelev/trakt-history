#!/usr/bin/env python3
"""
Mark a movie as watched on Trakt from the site.

push_watched() adds one play to the user's Trakt history, either now or on the
movie's release date. The movie is also remembered in
_data/trakt_marked.json, so it leaves the recommendations straight away
instead of after the next history update.
"""
import time
from datetime import datetime, timezone

import requests

import trakt_oauth
import trakt_ratings

# Long enough for the next scheduled update to bring the watch into history
KEEP_MARKS_SECONDS = 3 * 24 * 3600


class WatchedError(Exception):
    """A watch Trakt did not accept. status is what the site should answer with."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def push_watched(username, ids, when):
    """Add a movie to the user's Trakt history. ids holds 'imdb' and/or
    'trakt'; when is 'now' or 'released'. Raises WatchedError."""
    access_token = trakt_oauth.get_valid_access_token(username)
    if not access_token:
        raise WatchedError('session expired, please log in again', 401)
    watched_at = 'released' if when == 'released' else (
        datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z'))
    try:
        response = requests.post(
            f'{trakt_oauth.API_BASE}/sync/history',
            json={'movies': [{'ids': ids, 'watched_at': watched_at}]},
            headers=trakt_oauth.build_headers(access_token),
            timeout=30,
        )
    except requests.RequestException as e:
        print(f'Error: marking watched by {username} failed: {e}')
        raise WatchedError('could not reach Trakt')
    if response.status_code == 401:
        raise WatchedError('session expired, please log in again', 401)
    if response.status_code == 429:
        raise WatchedError('too many requests at once, try again in a moment', 429)
    if response.status_code not in (200, 201):
        print(f'Error: watch by {username} rejected ({response.status_code}): {response.text[:300]}')
        raise WatchedError(f'Trakt rejected it ({response.status_code})')
    try:
        body = response.json()
        not_found = (body.get('not_found') or {}).get('movies')
        added = (body.get('added') or {}).get('movies')
    except (ValueError, AttributeError):
        not_found, added = None, None
    if not_found or added == 0:
        raise WatchedError('Trakt does not know this movie', 404)


def _marks_path(username):
    return trakt_ratings._data_path(username, 'marked')


def marked_imdb_ids(username):
    """IMDb ids of the movies marked watched on the site lately."""
    return set(trakt_ratings._read_json(_marks_path(username), {}))


def remember(username, imdb_id):
    """Note a movie marked watched; drops marks old enough to be in history."""
    now = time.time()
    marks = trakt_ratings._read_json(_marks_path(username), {})
    marks = {k: t for k, t in marks.items() if now - t < KEEP_MARKS_SECONDS}
    marks[imdb_id] = now
    trakt_ratings.write_json(_marks_path(username), marks)
