"""
The site as a Stremio addon: one per logged-in user, at
/stremio/<key>/manifest.json, serving the catalogs stremio_catalogs.py saves.

Only catalogs are served. The ids are IMDb ids, so Stremio's own Cinemeta
addon fills in the details and stream addons work as usual.
"""
import os
import secrets
import threading
import time

from flask import (Blueprint, abort, flash, jsonify, redirect, render_template,
                   request, session, url_for)

import stremio_catalogs
import trakt_ratings
import trakt_recommendations

bp = Blueprint('stremio', __name__, url_prefix='/stremio')

PAGE = 100
_cache = {}  # username -> (file mtimes, catalogs)
_rebuilding = {}  # username -> when the rebuild of their AI lists started
_rebuilt = {}  # username -> (flash message, category) of their last rebuild, until shown
_rebuild_lock = threading.Lock()


def _user_catalogs(username):
    """The user's catalogs, rebuilt only when one of their files changes."""
    paths = [trakt_ratings._data_path(username, kind) for kind in ('raw', 'history')]
    paths += [trakt_recommendations.data_path(username), stremio_catalogs.data_path(username),
              stremio_catalogs.DETAILS_PATH]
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
    with _rebuild_lock:
        done = _rebuilt.pop(username, None)
    if done:
        flash(*done)
    url = stremio_catalogs.manifest_url(username, request.host_url)
    saved = stremio_catalogs.load(username)
    return render_template(
        'stremio.html', username=username, manifest_url=url,
        stremio_url='stremio://' + url.split('://', 1)[1],
        catalogs=[c for c in _user_catalogs(username) if c['metas']],
        updated=saved.get('updated'), ai_enabled=stremio_catalogs.ai_enabled(),
        instructions=stremio_catalogs.instructions(username),
        default_instructions=stremio_catalogs.DEFAULT_INSTRUCTIONS,
        instructions_max=stremio_catalogs.INSTRUCTIONS_MAX,
        rebuild_elapsed=int(time.time() - _rebuilding[username]) if username in _rebuilding else None,
    )


def _rebuild_message(result):
    if not result:
        return 'The rebuild stopped: log in with Trakt again.', 'error'
    if result.get('ai') is False:
        text, category = 'Rebuilt, but the AI lists failed: they keep their last picks.', 'error'
    else:
        text, category = 'Rebuilt: the AI lists are new.', 'success'
    stremio = result.get('stremio')
    if stremio in ('updated', 'installed'):
        text += f' The addon in your Stremio account is {stremio}.'
    elif stremio == 'unchanged':
        text += ' The catalogs kept their names, so Stremio needed no update.'
    elif stremio == 'failed':
        text += ' Updating the addon in Stremio failed: reinstall it to see new catalogs.'
        category = 'error'
    nuvio = result.get('nuvio')
    if nuvio in ('updated', 'installed'):
        text += f' In Nuvio it is {nuvio}.'
    elif nuvio == 'failed':
        text += ' Updating the addon in Nuvio failed.'
        category = 'error'
    return text, category


def _rebuild(username):
    try:
        done = _rebuild_message(stremio_catalogs.sync_user(username, force_ai=True))
    except Exception as e:
        print(f'Warning: rebuild for {username} failed: {e}')
        done = ('The rebuild failed. The lists keep what they had.', 'error')
    with _rebuild_lock:
        _rebuilding.pop(username, None)
        _rebuilt[username] = done


@bp.route('/rebuild-status')
def rebuild_status():
    """Whether the logged-in user's rebuild is still running, for the page to poll."""
    username = session.get('trakt_user')
    if not username:
        abort(401)
    response = jsonify({'rebuilding': username in _rebuilding})
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.route('/ai', methods=['POST'])
def ai_instructions():
    """Save the logged-in user's instructions for the AI lists; with
    action=rebuild, also make the lists again now, in the background."""
    username = session.get('trakt_user')
    if not username:
        abort(401)
    token = request.form.get('csrf_token') or ''
    if not secrets.compare_digest(token, session.get('csrf_token') or ''):
        abort(403)
    action = request.form.get('action')
    text = '' if action == 'reset' else request.form.get('instructions', '')
    stremio_catalogs.save_instructions(username, text)
    if action == 'rebuild' and stremio_catalogs.ai_enabled():
        with _rebuild_lock:
            start = username not in _rebuilding
            _rebuilding.setdefault(username, time.time())
        if start:
            threading.Thread(target=_rebuild, args=(username,), daemon=True).start()
        flash('Saved. The AI lists are being made again: this takes a few minutes.', 'success')
    elif action == 'reset':
        flash('Back to the default instructions. The AI lists follow them from the next update.', 'success')
    else:
        flash('Saved. The AI lists follow your instructions from the next update.', 'success')
    return redirect(url_for('stremio.install'))
