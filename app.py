#!/usr/bin/env python3
import os
import sys
import json
import re
import secrets
import subprocess
import importlib.util
import time
import requests
from datetime import datetime, timedelta
from flask import Flask, abort, render_template, jsonify, redirect, url_for, flash, request, send_from_directory, session
from itertools import zip_longest
from markupsafe import escape
from math import ceil
from dotenv import load_dotenv
from urllib.parse import quote, urlsplit

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), '.env'))

from urllib.parse import unquote
import site_pages
import trakt_cast
import trakt_oauth
import trakt_ratings
import trakt_recommendations
import trakt_watched
import threading
import stremio_addon
import stremio_catalogs

APP = Flask(__name__, template_folder='templates')
# The key signs login sessions, so there is no guessable default: without
# FLASK_SECRET a random one is used and logins end when the app restarts.
APP.secret_key = os.getenv('FLASK_SECRET') or secrets.token_hex(32)
APP.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
# Over HTTPS (the public site) the login cookie is never sent in clear; a
# plain-HTTP local setup keeps working without it.
APP.config['SESSION_COOKIE_SECURE'] = (os.getenv('TRAKT_REDIRECT_URI') or '').startswith('https://')
APP.register_blueprint(stremio_addon.bp)


@APP.after_request
def _security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Content-Security-Policy', "frame-ancestors 'none'")
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    if response.mimetype == 'application/json':
        response.headers.setdefault('X-Robots-Tag', 'noindex')
    if APP.config['SESSION_COOKIE_SECURE']:
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    return response


def _valid_csrf(token):
    expected = session.get('csrf_token')
    return bool(token and expected and secrets.compare_digest(token, expected))

# NOTE: Background updates are handled by a dedicated systemd service running
# scheduler.py (trakt-scheduler.service), independent of this web app. The web
# app no longer starts its own scheduler to avoid running two instances.

# Multi-user configuration
PRIMARY_USER = os.getenv('PRIMARY_USER')
if not PRIMARY_USER:
    raise ValueError("PRIMARY_USER must be set in .env file")
ADDITIONAL_USERS_STR = os.getenv('ADDITIONAL_USERS', '')
ADDITIONAL_USERS = [u.strip() for u in ADDITIONAL_USERS_STR.split(',') if u.strip()]
ALL_USERS = [PRIMARY_USER] + ADDITIONAL_USERS
ALL_USERS_KEY = 'all'  # sentinel selecting the combined cross-profile view

DATA_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '_data'))
CACHE_DURATION = int(os.getenv('CACHE_DURATION', 3600))

# 24 fills whole rows at 2, 3, 4, 6 and 8 columns
DEFAULT_PER_PAGE = 24
PER_PAGE_OPTIONS = [24, 48, 96]


@APP.template_filter('clean_url')
def clean_url_filter(endpoint, **kwargs):
    """Build path-based URLs like /genre/action/actor/Tom instead of ?genre=action&actor=Tom"""
    # Build path segments from parameters
    segments = []
    
    # Order matters for clean URLs - define the order we want
    param_order = ['view', 'user', 'genre', 'actor', 'search', 'media', 'period', 'year', 'rated', 'page', 'per_page']
    
    # Defaults to skip
    defaults = {
        'page': 1,
        'per_page': DEFAULT_PER_PAGE,
        'media': 'both',
        'period': 'all',
        'view': 'gallery',
        'user': ALL_USERS_KEY
    }

    # The combined view is the default; a specific user prefixes the URL with
    # /<username> (including the primary user).
    user_segment = None
    user_value = kwargs.get('user')
    if user_value and user_value != ALL_USERS_KEY:
        user_segment = quote(str(user_value), safe='')
    
    for param in param_order:
        if param not in kwargs:
            continue
        value = kwargs[param]
        # Skip empty, None, or default values
        if value is None or value == '' or (param in defaults and value == defaults[param]):
            continue
        # 'user' handled as leading segment
        if param == 'user':
            continue
        # URL encode the value and add as path segment: param/value
        encoded_value = quote(str(value), safe='')
        segments.append(f"{param}/{encoded_value}")
    
    if user_segment and segments:
        return '/' + user_segment + '/' + '/'.join(segments)
    if user_segment and not segments:
        return '/' + user_segment
    if segments:
        return '/' + '/'.join(segments)
    return '/'


APP.jinja_env.globals['clean_url'] = clean_url_filter


def site_root():
    """The public origin for canonical links: the one in TRAKT_REDIRECT_URI,
    since behind the reverse proxy the request itself arrives as plain HTTP."""
    parts = urlsplit(os.getenv('TRAKT_REDIRECT_URI') or '')
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return request.url_root.rstrip('/')


APP.jinja_env.globals['site_root'] = site_root


_actor_photos = {'mtime': None, 'photos': {}}


def actor_photo(name):
    """Photo URL for an actor, or None. The file is re-read when it changes."""
    try:
        mtime = os.path.getmtime(trakt_cast.PHOTOS_PATH)
    except OSError:
        return None
    if mtime != _actor_photos['mtime']:
        _actor_photos.update(mtime=mtime, photos=trakt_cast.load_photos()['photos'])
    return _actor_photos['photos'].get((name or '').lower())


APP.jinja_env.globals['actor_photo'] = actor_photo
APP.jinja_env.globals['title_path'] = site_pages.title_path
APP.jinja_env.globals['title_name'] = site_pages.title_name
APP.jinja_env.globals['site_name'] = site_pages.SITE_NAME
APP.jinja_env.filters['genre_label'] = site_pages.genre_label


@APP.template_filter('nice_date')
def nice_date_filter(value, style='short'):
    """'2026-08-14 22:43' -> '14 Aug' ('14 Aug 2025' for other years).

    style='long' gives '14 August 2026', style='weekday' the day name.
    Trakt uses the 1970 epoch for watches logged without a date.
    """
    try:
        dt = datetime.strptime((value or '')[:10], '%Y-%m-%d')
    except ValueError:
        dt = None
    if dt is None or dt.year <= 1970:
        return '' if style == 'weekday' else 'Date unknown'
    if style == 'weekday':
        return dt.strftime('%A')
    if style == 'long':
        return f"{dt.day} {dt.strftime('%B %Y')}"
    if dt.year == datetime.now().year:
        return f"{dt.day} {dt.strftime('%b')}"
    return f"{dt.day} {dt.strftime('%b %Y')}"


@APP.template_filter('runtime')
def runtime_filter(minutes):
    """173 -> '2h 53m'"""
    try:
        h, m = divmod(int(minutes or 0), 60)
    except (TypeError, ValueError):
        return ''
    return ' '.join(p for p in (f'{h}h' if h else '', f'{m}m' if m else '') if p)


@APP.template_filter('poster_type_size')
def poster_type_size_filter(title):
    """Type size (in % of poster width) that lets a title fill the stand-in poster."""
    title = title or '?'
    longest = max((len(w) for w in title.split()), default=1)
    return round(min(42, 195 / longest, 125 / len(title) ** 0.5), 1)


_YOUTUBE_ID = re.compile(r'(?:youtube\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/)|youtu\.be/)([\w-]{11})')


@APP.template_filter('youtube_id')
def youtube_id(url):
    """The video id of a YouTube link (Trakt's trailers are YouTube), or ''."""
    match = _YOUTUBE_ID.search(url or '')
    return match.group(1) if match else ''


def latest_by_user(items):
    """Most recent item per owner from a watched_at-desc, owner-tagged feed."""
    latest = {}
    for it in items:
        latest.setdefault(it.get('_user'), it)
    return latest


def get_user_data_path(username: str = None):
    """Get the data path for a given user. If username is None, uses primary user."""
    if username is None or username == PRIMARY_USER:
        # Primary user uses default path for backward compatibility
        return os.path.join(DATA_DIR, 'trakt_history.json')
    return os.path.join(DATA_DIR, f'trakt_history_{username}.json')


def get_user_raw_path(username: str = None):
    """Get the raw cache path for a given user."""
    if username is None or username == PRIMARY_USER:
        return os.path.join(DATA_DIR, 'trakt_raw.json')
    return os.path.join(DATA_DIR, f'trakt_raw_{username}.json')


def load_data(username: str = None):
    """Load history data for specified user (or primary user if None)."""
    data_path = get_user_data_path(username)
    if not os.path.exists(data_path):
        return {'generated_at': None, 'count': 0, 'items': []}
    with open(data_path, 'r') as f:
        return json.load(f)


def load_all_data():
    """Load and merge history across all users into a single, owner-tagged feed."""
    merged = []
    generated_ats = []
    for u in ALL_USERS:
        d = load_data(u)
        for it in d.get('items', []):
            it = dict(it)        # copy so we don't mutate cached dicts
            it['_user'] = u      # tag owner for display
            merged.append(it)
        if d.get('generated_at'):
            generated_ats.append(d['generated_at'])
    # most-recent first; watched_at "YYYY-MM-DD HH:MM" sorts lexically
    merged.sort(key=lambda it: it.get('watched_at') or '', reverse=True)
    return {
        'generated_at': max(generated_ats) if generated_ats else None,
        'generation_time': None,
        'count': len(merged),
        'items': merged,
    }


def group_watchers(items):
    """Collapse duplicate (type, trakt-id) entries into one card per title.

    Expects a watched_at-desc-sorted owner-tagged list, so the first
    occurrence (most recent watch) becomes the representative card.
    Adds it['watchers'] = [{'user', 'rating', 'watched_at', 'plays'}, ...],
    one entry per user, most-recent watcher first.
    """
    grouped = []
    by_key = {}
    for it in items:
        tid = (it.get('ids') or {}).get('trakt')
        # items without a trakt id get a unique key and never merge
        key = (it.get('type'), tid) if tid else ('_nogroup', id(it))
        rep = by_key.get(key)
        if rep is None:
            rep = dict(it)
            rep['watchers'] = []
            by_key[key] = rep
            grouped.append(rep)
        w = next((w for w in rep['watchers'] if w['user'] == it.get('_user')), None)
        if w is None:
            rep['watchers'].append({
                'user': it.get('_user'),
                'rating': it.get('rating'),
                'watched_at': it.get('watched_at'),
                'plays': 1,
            })
        else:
            w['plays'] += 1
            if w['rating'] is None and it.get('rating') is not None:
                w['rating'] = it.get('rating')
    return grouped


def title_key(item):
    """Identifies a title; every episode of a show shares the show's key."""
    if item.get('type') == 'show':
        return ('show', item.get('title'))
    if item.get('type') == 'episode':
        return ('show', (item.get('show') or {}).get('title') or item.get('title'))
    return ('movie', (item.get('ids') or {}).get('trakt') or item.get('title'))


def group_actors(items, name_search=None):
    """Actors with the number of distinct titles of theirs that were watched.

    Returns [(name, title_count), ...], most titles first and names A-Z. A
    show counts once however many of its episodes were watched.
    """
    names = {}   # lowercased name -> display name (the actor filter ignores case)
    titles = {}  # lowercased name -> set of title keys
    for it in items:
        key_of_title = title_key(it)
        for name in it.get('cast') or []:
            if not name:
                continue
            key = name.lower()
            names.setdefault(key, name)
            titles.setdefault(key, set()).add(key_of_title)
    needle = (name_search or '').lower()
    found = [(names[key], len(titles[key])) for key in names if needle in key]
    return sorted(found, key=lambda a: (-a[1], site_pages.ascii_fold(a[0]).lower()))


def actors_by_letter(actors):
    """[(letter, [(name, title_count), ...]), ...] from A to Z, then '#'."""
    letters = {}
    for name, count in sorted(actors, key=lambda a: site_pages.ascii_fold(a[0]).lower()):
        first = site_pages.ascii_fold(name)[:1].upper()
        letters.setdefault(first if 'A' <= first <= 'Z' else '#', []).append((name, count))
    return sorted(letters.items(), key=lambda pair: (pair[0] == '#', pair[0]))


# Actors with this many titles get a photo card in the Actors view
FEATURED_ACTOR_TITLES = 4


RECOMMENDATIONS = 16


def recommended_titles(username):
    """Trakt's recommendations for a user, movies and shows in turn, without
    anything already in their history."""
    watched = {title_key(it) for it in load_data(username).get('items', [])}
    marked = trakt_watched.marked_imdb_ids(username)
    found = trakt_recommendations.load(username)
    movies, shows = ([t for t in found.get(kind) or []
                      if title_key(t) not in watched and (t.get('ids') or {}).get('imdb') not in marked]
                     for kind in ('movies', 'shows'))
    mixed = [t for pair in zip_longest(movies, shows) for t in pair if t]
    return mixed[:RECOMMENDATIONS]


def catalog_rows(username, media='both', search=None):
    """The Stremio catalogs made for a user (AI lists first, then "Because you
    watched"), as [{'name', 'type', 'titles'}] with titles shaped like Trakt's
    recommendations so the rec_card macro shows them."""
    saved = stremio_catalogs.load(username)
    wanted = {'movies': 'movie', 'series': 'series'}.get(media)
    needle = (search or '').lower()
    # Movies watched since the catalogs were made, or just marked on the site
    seen = {(it.get('ids') or {}).get('imdb') for it in load_data(username).get('items', [])
            if it.get('type') == 'movie'} | trakt_watched.marked_imdb_ids(username)
    rows = []
    for cat in (saved.get('ai') or []) + (saved.get('related') or []):
        if wanted and cat.get('type') != wanted:
            continue
        titles = [{'title': m.get('name'), 'year': m.get('releaseInfo'), 'thumbnail': m.get('poster'),
                   'type': 'show' if m.get('type') == 'series' else 'movie', 'ids': {'imdb': m.get('id')}}
                  for m in cat.get('metas') or []
                  if (not needle or needle in (m.get('name') or '').lower())
                  and not (m.get('type') == 'movie' and m.get('id') in seen)]
        if titles:
            rows.append({'name': cat.get('name') or 'Untitled', 'type': cat.get('type'), 'titles': titles})
    return rows


GENRE_POSTERS = 3


def group_genres(items, name_search=None):
    """Genres by how many distinct titles were watched, most titles first.

    Returns [{'name', 'count', 'posters'}, ...]. A show counts once however
    many of its episodes were watched.
    """
    titles = {}  # lowercased genre (the genre filter ignores case) -> {title key: poster or None}
    for it in items:
        for name in it.get('genres') or []:
            if name:
                posters = titles.setdefault(name.lower(), {})
                key = title_key(it)
                posters[key] = posters.get(key) or it.get('thumbnail')
    needle = (name_search or '').lower().replace(' ', '-')
    genres = [{'name': name, 'count': len(posters), 'posters': posters}
              for name, posters in titles.items()
              if needle in name.replace(' ', '-')]
    genres.sort(key=lambda g: (-g['count'], g['name']))
    # Most titles have several genres. Small genres pick their posters first,
    # so that the same few don't show up on every tile.
    used = set()
    for g in reversed(genres):
        urls = list(dict.fromkeys(url for url in g['posters'].values() if url))
        urls.sort(key=lambda url: url in used)
        g['posters'] = urls[:GENRE_POSTERS]
        used.update(g['posters'])
    return genres


VIEW_MODES = ('gallery', 'calendar', 'actors', 'genres', 'recommendations')


@APP.route('/')
@APP.route('/<path:params>')
def index(params=None):
    # Parse path-based parameters like /genre/action/actor/Tom
    args = {}
    
    if params:
        parts = params.split('/')
        known_keys = {'view', 'user', 'genre', 'actor', 'search', 'media', 'period', 'year', 'rated', 'page', 'per_page'}

        # Support /<username> and /<username>/param/value
        if parts and (parts[0] in ALL_USERS or parts[0] == ALL_USERS_KEY) and parts[0] not in known_keys:
            args['user'] = parts[0]
            parts = parts[1:]

        # Parse pairs: param/value. A path the site does not make (a stray
        # segment, an unknown name or a missing value) is a 404, not the
        # home page under another address.
        if len(parts) % 2 or any(key not in known_keys or key == 'user' for key in parts[::2]):
            abort(404)
        for key, value in zip(parts[::2], parts[1::2]):
            args[key] = unquote(value)
        if args.get('view', 'gallery').strip().lower() not in VIEW_MODES \
                or args.get('media', 'both').strip().lower() not in ('both', 'movies', 'series') \
                or args.get('period', 'all').strip().lower() not in ('all', 'week', 'month', 'year') \
                or not str(args.get('page', '1')).isdigit() \
                or not str(args.get('per_page', '1')).isdigit():
            abort(404)
    
    # Merge with query string args (fallback for old URLs)
    for key in request.args:
        if key not in args:
            args[key] = request.args.get(key)
    
    # Get selected user (default to the combined cross-profile view)
    selected_user = args.get('user', ALL_USERS_KEY)
    if selected_user != ALL_USERS_KEY and selected_user not in ALL_USERS:
        selected_user = ALL_USERS_KEY

    data = load_all_data() if selected_user == ALL_USERS_KEY else load_data(selected_user)
    # pagination params
    try:
        page = max(1, int(args.get('page', 1)))
    except Exception:
        page = 1
    try:
        per_page = int(args.get('per_page', DEFAULT_PER_PAGE))
        if per_page <= 0:
            per_page = DEFAULT_PER_PAGE
    except Exception:
        per_page = DEFAULT_PER_PAGE

    # optional genre filter
    genre = args.get('genre')
    if genre:
        genre = genre.strip().lower()  # genres are stored lowercase

    # optional actor filter
    actor = args.get('actor')
    if actor:
        actor = actor.strip()

    # optional search filter
    search = args.get('search')
    if search:
        search = search.strip()

    # optional media filter: 'both' (default), 'movies', 'series'
    media = args.get('media', 'both') or 'both'
    media = media.strip().lower()
    if media not in ('both', 'movies', 'series'):
        media = 'both'

    # optional time-period filter: 'all', 'week', 'month', 'year'
    period = args.get('period', 'all') or 'all'
    period = period.strip().lower()
    if period not in ('all', 'week', 'month', 'year'):
        period = 'all'

    # optional release year filter
    release_year = args.get('year', '') or ''
    release_year = release_year.strip()

    # optional rated only filter
    rated_only = args.get('rated', '') or ''
    rated_only = rated_only.strip().lower()
    if rated_only not in ('yes', 'no', ''):
        rated_only = ''
    
    # optional view mode: 'gallery' (default), 'calendar', 'actors', 'genres'
    # or 'recommendations'
    view_mode = args.get('view', 'gallery') or 'gallery'
    view_mode = view_mode.strip().lower()
    if view_mode not in VIEW_MODES:
        view_mode = 'gallery'
    if view_mode == 'actors':
        actor = None  # the view lists every actor
    elif view_mode == 'genres':
        genre = None  # the view lists every genre

    # Filter items by genre when requested (case-insensitive match)
    items_all = data.get('items', [])
    if genre:
        def _match_genre(item):
            gs = item.get('genres') or []
            try:
                return any(g.lower() == genre.lower() for g in gs)
            except Exception:
                return False
        items_all = [it for it in items_all if _match_genre(it)]

    # Filter by actor when requested (case-insensitive match)
    if actor:
        def _match_actor(item):
            cast = item.get('cast') or []
            try:
                return any(a.lower() == actor.lower() for a in cast)
            except Exception:
                return False
        items_all = [it for it in items_all if _match_actor(it)]
        # /actor/tom%20hanks is /actor/Tom%20Hanks: one spelling, one address
        actor = next((a for it in items_all for a in it['cast'] if a and a.lower() == actor.lower()), actor)

    # A genre or actor with nothing behind it is an empty page: say so, so
    # search engines drop it, while people still get the page with its menus
    status = 404 if (genre or actor) and not items_all else 200
    requested_page = page

    # What an actor's or a genre's page says above its posters
    summary = None
    if genre or actor:
        summary = site_pages.summarise([dict(it, _user=it.get('_user') or selected_user) for it in items_all],
                                       without_actor=actor)

    # Filter by search query (searches title, actors, and year).
    # The actors and genres views search their own names instead.
    if search and view_mode not in ('actors', 'genres'):
        def _match_search(item):
            search_lower = search.lower()
            # Search in title
            title = item.get('title', '').lower()
            if search_lower in title:
                return True
            # Search in show title (for episodes)
            if item.get('type') == 'episode' and item.get('show'):
                show_title = item.get('show', {}).get('title', '').lower()
                if search_lower in show_title:
                    return True
            # Search in actors
            cast = item.get('cast') or []
            for actor_name in cast:
                if search_lower in actor_name.lower():
                    return True
            # Search by year (exact match)
            year = item.get('year')
            if year and str(year) == search:
                return True
            return False
        items_all = [it for it in items_all if _match_search(it)]

    # Filter by media type when requested
    if media == 'movies':
        items_all = [it for it in items_all if (it.get('type') == 'movie')]
    elif media == 'series':
        # 'series' here means episode entries
        items_all = [it for it in items_all if (it.get('type') == 'episode')]

    # Filter by time period when requested
    if period != 'all':
        now = datetime.now()
        
        def _parse_watched(item):
            watched = item.get('watched_at')
            if not watched:
                return None
            try:
                # Parse YYYY-MM-DD HH:MM format
                return datetime.strptime(watched, '%Y-%m-%d %H:%M')
            except Exception:
                return None
        
        if period == 'week':
            # Current week (Monday to Sunday)
            start_of_week = now - timedelta(days=now.weekday())
            start_of_week = start_of_week.replace(hour=0, minute=0, second=0, microsecond=0)
            items_all = [it for it in items_all if _parse_watched(it) and _parse_watched(it) >= start_of_week]
        elif period == 'month':
            # Current month
            start_of_month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            items_all = [it for it in items_all if _parse_watched(it) and _parse_watched(it) >= start_of_month]
        elif period == 'year':
            # Current year
            start_of_year = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
            items_all = [it for it in items_all if _parse_watched(it) and _parse_watched(it) >= start_of_year]

    # Filter by release year when requested
    if release_year:
        try:
            year_int = int(release_year)
            items_all = [it for it in items_all if it.get('year') == year_int]
        except ValueError:
            pass  # ignore invalid year input

    # Filter by rated only when requested
    if rated_only == 'yes':
        items_all = [it for it in items_all if it.get('rating') is not None]

    # Combined view: one card per title, carrying every user's watch info.
    # Runs after the filters so they keep per-watch semantics; the calendar
    # is a per-day diary, so it groups per date bucket below instead.
    if selected_user == ALL_USERS_KEY and view_mode == 'gallery':
        items_all = group_watchers(items_all)

    total = len(items_all)
    total_pages = max(1, ceil(total / per_page))
    if page > total_pages:
        page = total_pages

    start = (page - 1) * per_page
    end = start + per_page
    items = items_all[start:end]

    # Format generated_at to human-readable format
    def _format_generated_at(s):
        if not s:
            return None
        try:
            # Handle ISO format with Z or timezone
            if isinstance(s, str):
                # Replace Z with +00:00 for Python's fromisoformat
                s = s.replace('Z', '+00:00')
                # Handle fractional seconds if present
                if '.' in s and '+' in s:
                    # Split on + to separate datetime from timezone
                    dt_part, tz_part = s.rsplit('+', 1)
                    # Limit fractional seconds to 6 digits
                    if '.' in dt_part:
                        base, frac = dt_part.split('.')
                        frac = frac[:6]
                        s = f"{base}.{frac}+{tz_part}"
                dt = datetime.fromisoformat(s)
            else:
                dt = s
            # Convert to local timezone
            local_dt = dt.astimezone()
            return local_dt.strftime('%B %d, %Y at %I:%M %p')
        except Exception:
            return s

    # For calendar mode, group items by date and paginate by date
    calendar_items = None
    if view_mode == 'calendar':
        from collections import defaultdict
        calendar_items_dict = defaultdict(list)
        for it in items_all:
            watched_date = (it.get('watched_at') or '').split(' ')[0]
            # No date, or Trakt's 1970 epoch placeholder: one shared bucket
            if not watched_date or watched_date < '1971':
                watched_date = 'Unknown'
            calendar_items_dict[watched_date].append(it)
        # Most recent first, undated watches last
        sorted_dates = sorted(calendar_items_dict.keys(),
                              key=lambda d: '' if d == 'Unknown' else d, reverse=True)
        
        # Paginate by date
        total = len(sorted_dates)
        total_pages = max(1, ceil(total / per_page))
        if page > total_pages:
            page = total_pages
        start = (page - 1) * per_page
        end = start + per_page
        paginated_dates = sorted_dates[start:end]
        
        calendar_items = {
            date: (group_watchers(calendar_items_dict[date])
                   if selected_user == ALL_USERS_KEY else calendar_items_dict[date])
            for date in paginated_dates
        }
    
    # Actors view: one page with every actor
    actors_featured, actor_letters = None, None
    if view_mode == 'actors':
        actors = group_actors(items_all, search)
        actors_featured = [a for a in actors if a[1] >= FEATURED_ACTOR_TITLES]
        actor_letters = actors_by_letter(actors)
        total = len(actors)
        page = total_pages = 1
        items = []

    # Genres view: one page with every genre
    genre_groups = None
    if view_mode == 'genres':
        genre_groups = group_genres(items_all, search)
        total = len(genre_groups)
        page = total_pages = 1
        items = []

    # Recommendations view: the Stremio catalogs made for one person, the
    # logged-in one when the page shows everyone
    catalogs, catalogs_user, catalogs_updated = None, None, None
    if view_mode == 'recommendations':
        catalogs_user = selected_user if selected_user != ALL_USERS_KEY else (
            session.get('trakt_user') if session.get('trakt_user') in ALL_USERS else PRIMARY_USER)
        catalogs = catalog_rows(catalogs_user, media, search)
        catalogs_updated = _format_generated_at(stremio_catalogs.load(catalogs_user).get('updated'))
        # Trakt's own recommendations lead the page
        wanted = {'movies': 'movie', 'series': 'show'}.get(media)
        trakt_titles = [t for t in recommended_titles(catalogs_user)
                        if (not wanted or t.get('type') == wanted)
                        and (not search or search.lower() in (t.get('title') or '').lower())]
        if trakt_titles:
            catalogs.insert(0, {'name': f'Recommended for {catalogs_user}', 'by': 'by Trakt',
                                'type': media, 'titles': trakt_titles})
        total = len(catalogs)
        page = total_pages = 1
        items = []

    paged = {
        'generated_at': _format_generated_at(data.get('generated_at')),
        'generation_time': data.get('generation_time'),
        'count': total,
        'items': items,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'filter_genre': genre,
        'filter_actor': actor,
        'filter_search': search,
        'filter_media': media,
        'filter_period': period,
        'filter_year': release_year,
        'filter_rated': rated_only,
        'view_mode': view_mode,
        'calendar_items': calendar_items,
        'actors_featured': actors_featured,
        'actor_letters': actor_letters,
        'summary': summary,
        'genre_groups': genre_groups,
        'catalogs': catalogs,
        'catalogs_user': catalogs_user,
        'catalogs_updated': catalogs_updated,
    }

    # Keep a hand-typed or bookmarked page size selectable
    per_page_options = sorted(set(PER_PAGE_OPTIONS) | {per_page})
    
    # Get unique years from all items for the year dropdown
    all_years = set()
    for it in data.get('items', []):
        if it.get('year'):
            all_years.add(it.get('year'))
    available_years = sorted(all_years, reverse=True)
    
    # Calculate statistics from all items (unfiltered)
    all_items = data.get('items', [])
    stats = {}
    
    # Total watch time (sum of all runtimes)
    total_runtime = sum(it.get('runtime', 0) or 0 for it in all_items)
    stats['total_hours'] = round(total_runtime / 60, 1) if total_runtime else 0
    stats['total_days'] = round(total_runtime / 60 / 24, 1) if total_runtime else 0
    
    # Count movies vs episodes
    stats['total_movies'] = sum(1 for it in all_items if it.get('type') == 'movie')
    stats['total_episodes'] = sum(1 for it in all_items if it.get('type') == 'episode')
    
    # Most watched actor (from cast arrays)
    from collections import Counter
    actor_counter = Counter()
    for it in all_items:
        cast = it.get('cast', [])
        if isinstance(cast, list):
            for name in cast:
                if name:
                    actor_counter[name] += 1
    stats['top_actor'] = actor_counter.most_common(1)[0] if actor_counter else None
    
    # Most watched genre
    genre_counter = Counter()
    for it in all_items:
        genres = it.get('genres', [])
        if isinstance(genres, list):
            for name in genres:
                if name:
                    genre_counter[name] += 1
    stats['top_genre'] = genre_counter.most_common(1)[0] if genre_counter else None
    
    # Year with most watches (release year, not watch year)
    year_counter = Counter()
    for it in all_items:
        year = it.get('year')
        if year:
            year_counter[year] += 1
    stats['top_year'] = year_counter.most_common(1)[0] if year_counter else None
    
    # Average rating
    ratings = [it.get('rating') for it in all_items if it.get('rating') is not None]
    stats['avg_rating'] = round(sum(ratings) / len(ratings), 1) if ratings else None
    stats['rated_count'] = len(ratings)

    heading, page_title, description = site_pages.list_meta(
        None if selected_user == ALL_USERS_KEY else selected_user, ALL_USERS,
        view_mode, actor, genre, summary, stats, catalogs_user)
    # Only pages with at most one of person, genre, actor or view are indexed:
    # their combinations, and media, year, period, rated, search and paging,
    # only narrow a page that is indexed. Recommendations are personal.
    facets = [selected_user != ALL_USERS_KEY, genre, actor, view_mode != 'gallery']
    noindex = bool(sum(map(bool, facets)) > 1 or search or release_year or rated_only
                   or period != 'all' or media != 'both' or page > 1
                   or per_page != DEFAULT_PER_PAGE or view_mode == 'recommendations')
    path = clean_url_filter('index', user=selected_user, view=view_mode, genre=genre, actor=actor, search=search,
                            media=media, period=period, year=release_year, rated=rated_only,
                            page=page, per_page=per_page)
    image = actor_photo(actor) if actor else None
    if not image and (actor or genre):
        image = next((it['thumbnail'] for it in items_all if it.get('thumbnail')), None)
    trail = [('Everyone', '/')]
    if actor:
        trail += [('Actors', '/view/actors'), (actor, path)]
    elif genre:
        trail += [('Genres', '/view/genres'), (heading, path)]
    meta = page_meta(page_title + (f', page {page}' if page > 1 else ''), description, path, image, noindex,
                     [site_pages.breadcrumbs(site_root(), trail)] if len(trail) > 1 and not noindex else [])

    return render_template('index.html', data=paged, meta=meta, heading=heading, per_page_options=per_page_options, default_per_page=DEFAULT_PER_PAGE, available_years=available_years, stats=stats,
                           all_users=ALL_USERS, selected_user=selected_user, primary_user=PRIMARY_USER, view_mode=view_mode,
                           login_enabled=trakt_oauth.is_configured(),
                           latest=latest_by_user(all_items) if selected_user == ALL_USERS_KEY else {}), \
        404 if requested_page > page else status


def page_meta(title, description, path, image=None, noindex=False, schema=()):
    """What templates/_head.html needs to describe a page."""
    if site_pages.SITE_NAME not in title:
        title = f'{title} | {site_pages.SITE_NAME}'
    return {'title': title, 'description': description, 'url': site_root() + path,
            'image': image, 'noindex': noindex, 'schema': list(schema)}


@APP.route('/movie/<slug>', defaults={'kind': 'movie'})
@APP.route('/show/<slug>', defaults={'kind': 'show'})
def title(kind, slug):
    """One movie or show: who watched it, their ratings, cast and trailer."""
    page = site_pages.title_page(load_all_data()['items'], kind, slug, group_watchers)
    if not page:
        abort(404)
    page_title, description = site_pages.title_meta(page)
    root = site_root()
    trail = [('Everyone', '/')]
    if page['genres']:
        trail.append((site_pages.genre_label(page['genres'][0]),
                      clean_url_filter('index', genre=page['genres'][0].lower())))
    trail.append((page['name'], page['path']))
    meta = page_meta(page_title, description, page['path'], page['thumbnail'],
                     schema=[site_pages.title_schema(page, root), site_pages.breadcrumbs(root, trail)])
    return render_template('title.html', page=page, meta=meta, all_users=ALL_USERS, selected_user=ALL_USERS_KEY)


@APP.errorhandler(404)
def not_found(error):
    # Stremio and other programs ask for JSON; they get no page
    if request.path.endswith('.json') or request.path.startswith(('/api/', '/static/')):
        return error
    meta = page_meta('Page not found', 'There is no page at this address.', request.path, noindex=True)
    return render_template('404.html', meta=meta, all_users=ALL_USERS, selected_user=ALL_USERS_KEY), 404


@APP.route('/favicon.ico')
def favicon():
    return send_from_directory(os.path.join(APP.root_path, 'static', 'img'), 'favicon.ico', max_age=86400)


@APP.route('/robots.txt')
def robots_txt():
    lines = ['User-agent: *', 'Allow: /']
    lines += [f'Disallow: {p}' for p in ('/api/', '/raw', '/auth/', '/stremio/', '/refresh',
                                         '/rate', '/watched', '/trailer', '/imdb-rating')]
    lines += ['', f'Sitemap: {site_root()}/sitemap.xml', '']
    return APP.response_class('\n'.join(lines), mimetype='text/plain')


@APP.route('/sitemap.xml')
def sitemap_xml():
    """The pages meant for search: everyone, each person, each movie and show,
    each genre, and actors with more than one title. Actors with a single
    title stay reachable from their titles, but say little of their own.
    Combinations are noindex (see index())."""
    items = load_all_data().get('items', [])
    by_user, by_genre, by_actor, by_title = {}, {}, {}, {}
    for it in items:
        by_user.setdefault(it['_user'], []).append(it)
        by_title.setdefault(site_pages.title_path(it), []).append(it)
        for g in {g.lower() for g in it.get('genres') or [] if g}:
            by_genre.setdefault(g, []).append(it)
        for a in dict.fromkeys(a for a in it.get('cast') or [] if a):
            # the first spelling seen is the one an actor's page uses
            by_actor.setdefault(a.lower(), (a, []))[1].append(it)
    pages = [('/', items)]
    pages += [(clean_url_filter('index', user=u), by_user.get(u, [])) for u in ALL_USERS]
    pages += [(clean_url_filter('index', view=v), items) for v in ('actors', 'genres', 'calendar')]
    pages += [(clean_url_filter('index', genre=g), found) for g, found in sorted(by_genre.items())]
    pages += [(clean_url_filter('index', actor=name), found) for _, (name, found) in sorted(by_actor.items())
              if len({title_key(it) for it in found}) > 1]
    pages += sorted(by_title.items())
    root = site_root()
    body = ''
    for path, found in pages:
        day = site_pages.last_watch(found)
        lastmod = f'<lastmod>{day}</lastmod>' if day else ''
        body += f'<url><loc>{escape(root + path)}</loc>{lastmod}</url>'
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>\n')
    return APP.response_class(xml, mimetype='application/xml')


@APP.route('/auth/login')
def login():
    if not trakt_oauth.is_configured():
        flash('Trakt login is not configured on this site.', 'error')
        return redirect(url_for('index'))
    session['oauth_state'] = secrets.token_urlsafe(32)
    session['oauth_verifier'] = trakt_oauth.new_code_verifier()
    return redirect(trakt_oauth.build_authorize_url(session['oauth_state'], session['oauth_verifier']))


@APP.route('/auth/trakt/callback')
def trakt_callback():
    expected_state = session.pop('oauth_state', None)
    verifier = session.pop('oauth_verifier', None)
    state = request.args.get('state')
    if not state or not verifier or state != expected_state:
        flash('Login failed: invalid OAuth state.', 'error')
        return redirect(url_for('index'))

    code = request.args.get('code')
    if not code:
        flash('Login was cancelled or denied.', 'error')
        return redirect(url_for('index'))

    token_data = trakt_oauth.exchange_code_for_token(code, verifier)
    if not token_data:
        flash('Login failed: could not exchange authorization code.', 'error')
        return redirect(url_for('index'))

    names = trakt_oauth.fetch_authenticated_usernames(token_data['access_token'])
    if not names:
        flash('Login failed: could not verify Trakt account.', 'error')
        return redirect(url_for('index'))

    # Trakt names are case-insensitive; use the spelling from .env
    configured = {u.lower(): u for u in ALL_USERS}
    username = next((configured[n.lower()] for n in names if n.lower() in configured), None)
    if not username:
        flash('This Trakt account is not configured for this site.', 'error')
        return redirect(url_for('index'))

    trakt_oauth.save_token(username, token_data)
    session['trakt_user'] = username
    session['csrf_token'] = secrets.token_urlsafe(32)
    try:
        trakt_ratings.sync_user(username)
    except Exception as e:
        # The scheduler will pick the ratings up; don't fail the login over it
        APP.logger.warning('Ratings sync after login failed for %s: %s', username, e)
    # First Stremio catalogs in the background; later ones come with history updates
    if not stremio_catalogs.load(username):
        threading.Thread(target=stremio_catalogs.sync_user, args=(username,), daemon=True).start()
    flash(f'Logged in as {username}.', 'success')
    return redirect(url_for('index', user=username))


@APP.route('/auth/logout')
def logout():
    session.pop('trakt_user', None)
    session.pop('csrf_token', None)
    flash('Logged out.', 'success')
    return redirect(url_for('index'))


@APP.route('/rate', methods=['POST'])
def rate():
    logged_in_user = session.get('trakt_user')
    if not logged_in_user:
        return jsonify({'error': 'not logged in'}), 401

    if not _valid_csrf(request.headers.get('X-CSRF-Token')):
        return jsonify({'error': 'invalid csrf token'}), 403

    payload = request.get_json(silent=True) or {}
    item_type = payload.get('type')
    trakt_id = payload.get('trakt_id')
    rating = payload.get('rating')

    if item_type not in ('movie', 'episode'):
        return jsonify({'error': 'invalid type'}), 400
    try:
        trakt_id = int(trakt_id)
        rating = int(rating)
    except (TypeError, ValueError):
        return jsonify({'error': 'invalid trakt_id or rating'}), 400
    if not 1 <= rating <= 10:
        return jsonify({'error': 'rating must be between 1 and 10'}), 400

    try:
        trakt_ratings.push_rating(logged_in_user, item_type, trakt_id, rating)
    except trakt_ratings.RatingError as e:
        if e.status == 401:
            session.pop('trakt_user', None)
            session.pop('csrf_token', None)
        return jsonify({'error': str(e)}), e.status

    trakt_ratings.set_local_rating(logged_in_user, item_type, trakt_id, rating)
    return jsonify({'success': True, 'rating': rating})


@APP.route('/watched', methods=['POST'])
def watched():
    """Mark a recommended movie as watched, now or on its release date."""
    logged_in_user = session.get('trakt_user')
    if not logged_in_user:
        return jsonify({'error': 'not logged in'}), 401
    if not _valid_csrf(request.headers.get('X-CSRF-Token')):
        return jsonify({'error': 'invalid csrf token'}), 403

    payload = request.get_json(silent=True) or {}
    when = payload.get('when')
    imdb_id = payload.get('imdb')
    if when not in ('now', 'released'):
        return jsonify({'error': 'invalid when'}), 400
    if not (isinstance(imdb_id, str) and re.fullmatch(r'tt\d+', imdb_id)):
        return jsonify({'error': 'invalid imdb id'}), 400

    try:
        trakt_watched.push_watched(logged_in_user, {'imdb': imdb_id}, when)
    except trakt_watched.WatchedError as e:
        if e.status == 401:
            session.pop('trakt_user', None)
            session.pop('csrf_token', None)
        return jsonify({'error': str(e)}), e.status

    trakt_watched.remember(logged_in_user, imdb_id)
    return jsonify({'success': True})


# Trailers looked up on Trakt, by (type, imdb id): {'youtube': id or ''}
_trailer_cache = {}


@APP.route('/trailer')
def trailer():
    """The YouTube trailer of a title that was saved without one (the
    Stremio catalogs keep only an IMDb id), looked up on Trakt."""
    imdb_id = request.args.get('imdb', '')
    kind = request.args.get('type', 'movie')
    if not re.fullmatch(r'tt\d+', imdb_id) or kind not in ('movie', 'show'):
        return jsonify({'error': 'invalid title'}), 400
    key = (kind, imdb_id)
    if key not in _trailer_cache:
        try:
            response = requests.get(
                f'{trakt_oauth.API_BASE}/search/imdb/{imdb_id}',
                headers=trakt_oauth.build_headers(),
                params={'type': kind, 'extended': 'full'},
                timeout=15,
            )
            response.raise_for_status()
        except requests.RequestException:
            return jsonify({'error': 'Trakt did not answer'}), 502
        url = next(((row.get(kind) or {}).get('trailer') for row in response.json()
                    if (row.get(kind) or {}).get('trailer')), None)
        _trailer_cache[key] = {'youtube': youtube_id(url)}
    return jsonify(_trailer_cache[key])


# IMDb ratings from Cinemeta, by (type, imdb id): {'rating': '7.4' or ''}
_imdb_rating_cache = {}


@APP.route('/imdb-rating')
def imdb_rating():
    """A title's IMDb rating, looked up on Cinemeta (Stremio's metadata,
    which carries IMDb's ratings) when a poster is first hovered."""
    imdb_id = request.args.get('imdb', '')
    kind = request.args.get('type', 'movie')
    if not re.fullmatch(r'tt\d+', imdb_id) or kind not in ('movie', 'show'):
        return jsonify({'error': 'invalid title'}), 400
    key = (kind, imdb_id)
    if key not in _imdb_rating_cache:
        try:
            response = requests.get(
                f"https://v3-cinemeta.strem.io/meta/{'series' if kind == 'show' else 'movie'}/{imdb_id}.json",
                timeout=10,
            )
            response.raise_for_status()
            meta = response.json().get('meta') or {}
        except (requests.RequestException, ValueError):
            return jsonify({'error': 'Cinemeta did not answer'}), 502
        rating = str(meta.get('imdbRating') or '').strip()
        _imdb_rating_cache[key] = {'rating': rating if re.fullmatch(r'\d+(\.\d+)?', rating) else ''}
    return jsonify(_imdb_rating_cache[key])


@APP.route('/api/history')
def api_history():
    selected_user = request.args.get('user', PRIMARY_USER)
    if selected_user not in ALL_USERS:
        selected_user = PRIMARY_USER
    data = load_data(selected_user)
    return jsonify(data)


@APP.route('/raw')
def raw():
    """Return the raw cached Trakt response (first item) for debugging."""
    if not session.get('trakt_user'):
        return jsonify({'error': 'not logged in'}), 401
    selected_user = request.args.get('user', PRIMARY_USER)
    if selected_user not in ALL_USERS:
        selected_user = PRIMARY_USER
    raw_path = get_user_raw_path(selected_user)
    if not os.path.exists(raw_path):
        return jsonify({'error': 'raw cache not found'}), 404
    try:
        with open(raw_path, 'r') as f:
            raw = json.load(f)
        # return first item and total count for quick inspection
        return jsonify({'count': len(raw), 'first': raw[0] if raw else None})
    except (OSError, ValueError):
        APP.logger.exception('Reading %s failed', raw_path)
        return jsonify({'error': 'raw cache not readable'}), 500


@APP.route('/refresh', methods=['POST'])
def refresh():
    # Starts a Trakt update, which spends the app's API quota: logged-in users only
    if not session.get('trakt_user'):
        abort(401)
    if not _valid_csrf(request.form.get('csrf_token')):
        abort(403)
    selected_user = request.form.get('user', PRIMARY_USER)
    if selected_user not in ALL_USERS:
        selected_user = PRIMARY_USER
    
    # Prefer running the centralized updater script to ensure consistent
    # season-resolution and normalization. This keeps resolver logic in one place.
    updater = os.path.join(os.path.dirname(__file__), 'scripts', 'update_trakt_local.py')
    if not os.path.exists(updater):
        flash('Updater script not found: scripts/update_trakt_local.py', 'error')
        return redirect(url_for('index', user=selected_user))

    # Check data freshness
    data_path = get_user_data_path(selected_user)
    try:
        if os.path.exists(data_path):
            mtime = os.path.getmtime(data_path)
            age = time.time() - mtime
            if age < CACHE_DURATION:
                flash(f'Data is fresh (updated {int(age)}s ago). Skipping refresh.', 'success')
                return redirect(url_for('index', user=selected_user))

        # Run the updater for this user with --no-cast and --no-enrichment for faster web refreshes
        # Cast fetching and show enrichment require many API calls and can take 5-10+ minutes
        # Users can run manually with full data: python3 scripts/update_trakt_local.py --user <username>
        # Increase timeout to 15 minutes for very slow connections
        venv_python = os.path.join(os.path.dirname(__file__), '.venv', 'bin', 'python')
        python_exec = sys.executable
        if not python_exec or not os.path.exists(python_exec):
            python_exec = venv_python if os.path.exists(venv_python) else 'python3'
        cmd = [python_exec, updater, '--user', selected_user]
        # Incremental updates are fast and ratings are always fetched fresh on every run
        proc = subprocess.run(
            cmd,
            cwd=os.path.dirname(__file__), 
            capture_output=True, 
            text=True, 
            timeout=900
        )
        if proc.returncode == 0:
            flash(f'Refresh completed successfully for {selected_user}', 'success')
        else:
            msg = proc.stderr.strip() or proc.stdout.strip() or f'return code {proc.returncode}'
            APP.logger.error('Refresh for %s failed: %s', selected_user, msg[-2000:])
            flash('Refresh failed; the details are in the app log.', 'error')
    except subprocess.TimeoutExpired:
        flash('Refresh timed out after 15 minutes. Try running manually: python3 scripts/update_trakt_local.py --user <username>', 'error')
    except Exception:
        APP.logger.exception('Running the updater failed')
        flash('Failed to run the updater; the details are in the app log.', 'error')

    return redirect(url_for('index', user=selected_user))


if __name__ == '__main__':
    # Background updates run via the dedicated trakt-scheduler.service.
    APP.run(host='0.0.0.0', port=int(os.getenv('PORT', 5000)), debug=os.getenv('FLASK_DEBUG', '0') == '1')
