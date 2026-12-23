#!/usr/bin/env python3
"""
What the site's pages say about themselves: addresses of title pages, page
titles, descriptions, summaries and structured data for search engines.

Works on history items only, so nothing here touches Flask or files. Items
carry their owner in '_user' (see app.load_all_data).
"""
import re
import unicodedata
import zlib
from collections import Counter
from urllib.parse import quote

SITE_NAME = 'Trakt history'
MAX_DESCRIPTION = 158
RELATED = 8


def plural(count, one, many=None):
    return f"{count:,} {one if count == 1 else many or one + 's'}"


def join_words(words):
    words = list(words)
    if len(words) < 2:
        return ''.join(words)
    return ', '.join(words[:-1]) + ' and ' + words[-1]


def genre_label(genre):
    return (genre or '').replace('-', ' ').capitalize()


def ascii_fold(text):
    """'Saldaña' -> 'Saldana', for addresses and A-Z order."""
    decomposed = unicodedata.normalize('NFKD', text or '')
    return ''.join(c for c in decomposed if not unicodedata.combining(c))


def slugify(text):
    slug = re.sub(r'[^a-z0-9]+', '-', ascii_fold(text).lower().replace("'", '')).strip('-')
    # A title without a single Latin letter or digit still needs an address
    return slug or f"t{zlib.crc32((text or '').encode('utf-8')):08x}"


def title_kind(item):
    return 'movie' if item.get('type') == 'movie' else 'show'


def title_name(item):
    """The movie's or the show's name; never an episode's when the show is known."""
    if item.get('type') == 'episode':
        return (item.get('show') or {}).get('title') or item.get('title') or 'Untitled'
    return item.get('title') or 'Untitled'


def title_slug(item):
    if title_kind(item) == 'movie':
        slug = (item.get('ids') or {}).get('slug')
        # Trakt's slugs tell remakes apart by year
        return slug or slugify(f"{title_name(item)} {item.get('year') or ''}")
    return slugify(title_name(item))


def title_path(item):
    return f"/{title_kind(item)}/{quote(title_slug(item), safe='')}"


def distinct_titles(items):
    """{path: first item}: every episode of a show counts as the one show."""
    titles = {}
    for it in items:
        titles.setdefault(title_path(it), it)
    return titles


def last_watch(items):
    """Day of the latest dated watch, or None (1970 is Trakt's 'no date')."""
    days = [d for d in ((it.get('watched_at') or '')[:10] for it in items) if d > '1971']
    return max(days) if days else None


def average_rating(items):
    """(average, number of ratings), counting a rewatched title's rating once."""
    ratings = {}
    for n, it in enumerate(items):
        if it.get('rating') is not None:
            key = (it.get('ids') or {}).get('trakt') or f'#{n}'
            ratings[(it.get('_user'), it.get('type'), key)] = it['rating']
    if not ratings:
        return None, 0
    return round(sum(ratings.values()) / len(ratings), 1), len(ratings)


def summarise(items, without_actor=None):
    """Counts for the introduction of an actor's or a genre's page."""
    titles = distinct_titles(items)
    movies = sum(1 for path in titles if path.startswith('/movie/'))
    watchers, cast = {}, {}
    for it in items:
        path = title_path(it)
        if it.get('_user'):
            watchers.setdefault(it['_user'], set()).add(path)
        for name in it.get('cast') or []:
            if name and name.lower() != (without_actor or '').lower():
                cast.setdefault(name, set()).add(path)
    average, rated = average_rating(items)
    return {
        'titles': len(titles),
        'movies': movies,
        'shows': len(titles) - movies,
        'only': next(iter(titles.values())) if len(titles) == 1 else None,
        'watchers': sorted(((u, len(p)) for u, p in watchers.items()), key=lambda w: (-w[1], w[0])),
        'average': average,
        'rated': rated,
        'cast': sorted(((n, len(p)) for n, p in cast.items()), key=lambda c: (-c[1], c[0]))[:5],
        'names': list(dict.fromkeys(title_name(it) for it in titles.values())),
    }


def count_phrase(summary):
    parts = []
    if summary['movies']:
        parts.append(plural(summary['movies'], 'movie'))
    if summary['shows']:
        parts.append(plural(summary['shows'], 'show'))
    return ' and '.join(parts)


def shorten(text, limit=MAX_DESCRIPTION):
    if len(text) <= limit:
        return text
    return text[:limit - 1].rsplit(' ', 1)[0].rstrip(' ,;:.') + '…'


def with_year(item):
    return f"{title_name(item)} ({item['year']})" if item.get('year') else title_name(item)


def list_meta(user, users, view, actor, genre, summary, stats, catalogs_user=None):
    """(heading, page title, description) of a page of the history. user is
    None for everyone. The heading is None where the person's name leads."""
    we_have = f'{user} has' if user else "we've"
    rating = ''
    if summary and summary['average']:
        rating = f" Average rating {summary['average']} out of 10."

    if (actor or genre) and not summary['titles']:
        name = actor or genre_label(genre)
        return name, f'{name}: nothing watched yet', f'No watched movies or shows for {name}.'
    if actor:
        only = summary['only']
        if only:
            title = f'{actor} in {with_year(only)}'
            text = f"{actor} in {with_year(only)}: who watched it, when, and how they rated it.{rating}"
        else:
            title = f"{actor}: {count_phrase(summary)} {we_have} watched"
            text = f"{count_phrase(summary)} with {actor}, with dates and ratings.{rating} " \
                   f"Including {join_words(summary['names'][:4])}."
        return actor, title, shorten(text)
    if genre:
        label = genre_label(genre)
        title = f"{label}: {count_phrase(summary)} {we_have} watched"
        text = f"{label} titles {we_have} watched and rated: {count_phrase(summary)}.{rating}"
        if summary['names']:
            text += f" Latest: {join_words(summary['names'][:3])}."
        return label, title, shorten(text)

    whose = f"{user}'s" if user else 'our'
    if view == 'actors':
        return 'Actors', f'Actors in the movies and shows {we_have} watched', \
            f'Every actor in {whose} watch history, from the most watched to one-offs, with the titles they were in.'
    if view == 'genres':
        return 'Genres', f'Movies and shows {we_have} watched, by genre', \
            f'{whose[0].upper() + whose[1:]} watch history by genre, from drama to documentaries, with the number of titles in each.'
    if view == 'calendar':
        return 'Calendar', f'Watch diary: what {user or "we"} watched, day by day', \
            f'A day-by-day diary of the movies and episodes {we_have} watched, with ratings.'
    if view == 'recommendations':
        return 'Recommendations', f'Recommendations for {catalogs_user}', \
            f'Movies and shows picked for {catalogs_user} from their watch history.'

    counts = f"{plural(stats['total_movies'], 'movie')} and {plural(stats['total_episodes'], 'episode')}"
    if user:
        text = f"{counts} watched by {user}, {plural(round(stats['total_days']), 'day')} of screen time, with dates and ratings."
        if stats.get('top_actor'):
            text += f" Most watched actor: {stats['top_actor'][0]}."
        return None, f"{user}'s watch history: {counts}", shorten(text)
    text = f"What {join_words(users)} watched: {counts}, with dates, ratings, actors and genres."
    return None, f'{SITE_NAME}: {counts} watched and rated', shorten(text)


def title_page(items, kind, slug, group_watchers):
    """Everything the page of one movie or show needs, or None when nobody
    watched it. items is the whole history, latest watch first."""
    found = [it for it in items if title_kind(it) == kind and title_slug(it) == slug]
    if not found:
        return None
    first = found[0]
    genres = list(dict.fromkeys(g for it in found for g in it.get('genres') or [] if g))
    cast_counts = Counter(n for it in found for n in dict.fromkeys(it.get('cast') or []) if n)

    viewers = {}
    for it in found:
        v = viewers.setdefault(it.get('_user'), {'user': it.get('_user'), 'watched_at': it.get('watched_at'),
                                                 'plays': 0, 'episodes': set(), 'items': []})
        v['plays'] += 1
        v['episodes'].add((it.get('season'), it.get('number')))
        v['items'].append(it)
    for v in viewers.values():
        v['episodes'] = len(v['episodes'])
        v['rating'], _ = average_rating(v.pop('items'))
        if kind == 'movie' and v['rating'] is not None:
            v['rating'] = int(v['rating'])

    episodes = []
    if kind == 'show':
        episodes = sorted(group_watchers([it for it in found if it.get('type') == 'episode']),
                          key=lambda e: (e.get('season') is None, e.get('season') or 0, e.get('number') or 0))
    average, rated = average_rating(found)
    ids = first.get('ids') or {}
    return {
        'kind': kind,
        'path': title_path(first),
        'name': title_name(first),
        'year': first.get('year'),
        'runtime': first.get('runtime') if kind == 'movie' else None,
        'thumbnail': next((it['thumbnail'] for it in found if it.get('thumbnail')), None),
        'trailer': next((it['trailer'] for it in found if it.get('trailer')), None),
        # An episode's ids are the episode's own, not the show's
        'imdb': ids.get('imdb') if first.get('type') != 'episode' else None,
        'trakt': ids.get('trakt') if kind == 'movie' else None,
        'genres': genres,
        'cast': [name for name, _ in cast_counts.most_common(12)],
        'viewers': list(viewers.values()),
        'episodes': episodes,
        'average': average,
        'rated': rated,
        'related': related_titles(items, title_path(first), genres, cast_counts),
    }


def related_titles(items, path, genres, cast):
    """Other titles in the history sharing actors, then genres."""
    genres, cast = set(genres), {n.lower() for n in cast}
    scored = []
    for other, it in distinct_titles(items).items():
        if other == path:
            continue
        shared_cast = len(cast & {(n or '').lower() for n in it.get('cast') or []})
        shared_genres = len(genres & set(it.get('genres') or []))
        if shared_cast or shared_genres > 1:
            scored.append((shared_cast * 3 + shared_genres, it))
    scored.sort(key=lambda s: -s[0])  # stable, so ties stay latest first
    return [it for _, it in scored[:RELATED]]


def title_meta(page):
    """(page title, description) of a movie's or a show's page."""
    name = f"{page['name']} ({page['year']})" if page['year'] else page['name']
    people = join_words(v['user'] for v in page['viewers'] if v['user'])
    text = f'{name}, watched by {people}'
    if page['average']:
        text += f" and rated {page['average']} out of 10"
    text += '.'
    if page['cast']:
        text += f" With {join_words(page['cast'][:3])}."
    if page['genres']:
        text += f" {join_words(genre_label(g) if n == 0 else g.replace('-', ' ') for n, g in enumerate(page['genres'][:3]))}."
    return f'{name}: who watched it and ratings', shorten(text)


def breadcrumbs(root, trail):
    """BreadcrumbList for [(name, path), ...]."""
    return {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': [
            {'@type': 'ListItem', 'position': n, 'name': name, 'item': root + path}
            for n, (name, path) in enumerate(trail, 1)],
    }


def title_schema(page, root):
    data = {
        '@context': 'https://schema.org',
        '@type': 'Movie' if page['kind'] == 'movie' else 'TVSeries',
        'name': page['name'],
        'url': root + page['path'],
    }
    if page['thumbnail']:
        data['image'] = page['thumbnail']
    if page['year']:
        data['dateCreated'] = str(page['year'])
    if page['genres']:
        data['genre'] = [genre_label(g) for g in page['genres']]
    if page['cast']:
        data['actor'] = [{'@type': 'Person', 'name': n} for n in page['cast']]
    if page['imdb']:
        data['sameAs'] = f"https://www.imdb.com/title/{page['imdb']}/"
    return data
