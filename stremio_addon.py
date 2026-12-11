"""
The site as a Stremio addon: one per logged-in user, at
/stremio/<key>/manifest.json, serving the catalogs stremio_catalogs.py saves.

Only catalogs are served. The ids are IMDb ids, so Stremio's own Cinemeta
addon fills in the details and stream addons work as usual.
"""
import os

from flask import Blueprint, abort, jsonify, render_template, request, session

import stremio_catalogs
import trakt_ratings
import trakt_recommendations

bp = Blueprint('stremio', __name__, url_prefix='/stremio')

PAGE = 100
_cache = {}  # username -> (file mtimes, catalogs)


def _user_catalogs(username):
    """The user's catalogs, rebuilt only when one of their files changes."""
    paths = [trakt_ratings._data_path(username, kind) for kind in ('raw', 'history')]
    paths += [trakt_recommendations.data_path(username), stremio_catalogs.data_path(username)]
    stamp = tuple(os.path.getmtime(p) if os.path.exists(p) else 0 for p in paths)
    cached = _cache.get(username)
    if not cached or cached[0] != stamp:
        cached = _cache[username] = (stamp, stremio_catalogs.catalogs(username))
    return cached[1]


def _user(key):
    username = stremio_catalogs.user_for_key(key)
    if not username:
        abort(404)
    return username


@bp.after_request
def _cors(response):
    # Stremio's web and desktop apps fetch addons cross-origin
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Headers'] = '*'
    response.headers.setdefault('Cache-Control', 'max-age=900')
    return response


@bp.route('/<key>/manifest.json')
def manifest(key):
    username = _user(key)
    return jsonify(stremio_catalogs.manifest(username, _user_catalogs(username)))


@bp.route('/<key>/catalog/<kind>/<cid>.json')
@bp.route('/<key>/catalog/<kind>/<cid>/<extra>.json')
def catalog(key, kind, cid, extra=None):
    username = _user(key)
    skip = 0
    for part in (extra or '').split('&'):
        name, _, value = part.partition('=')
        if name == 'skip' and value.isdigit():
            skip = int(value)
    found = next((c for c in _user_catalogs(username)
                  if c['id'] == cid and c['type'] == kind), None)
    metas = found['metas'][skip:skip + PAGE] if found else []
    return jsonify({'metas': metas})


@bp.route('/')
def install():
    """The logged-in user's addon URL, with an install link."""
    username = session.get('trakt_user')
    if not username:
        return render_template('stremio.html', username=None)
    url = stremio_catalogs.manifest_url(username, request.host_url)
    saved = stremio_catalogs.load(username)
    return render_template(
        'stremio.html', username=username, manifest_url=url,
        stremio_url='stremio://' + url.split('://', 1)[1],
        catalogs=[c for c in _user_catalogs(username) if c['metas']],
        updated=saved.get('updated'), ai_enabled=stremio_catalogs.ai_enabled(),
    )
