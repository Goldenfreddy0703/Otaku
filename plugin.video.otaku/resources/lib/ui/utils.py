"""utils.py - List-Item Allocation & Search History
==================================================
Helpers for creating Kodi directory items, managing search history,
detecting season numbers, and running parallel operations.

Sections
--------
Item Allocation   - allocate_item, parse_view, artwork path cache
Search History    - search_history, parse_history_view, URL mappings
Season Detection  - get_season, resolve_season, get_source_context, get_search_titles
Parallel Helpers  - parallel_fetch, parallel_process
"""

import os
import re
import concurrent.futures

from functools import partial
from resources.lib.ui import control, database


# ═══════════════════════════════════════════════════════════════════════════
#  Item Allocation & Artwork Cache
# ═══════════════════════════════════════════════════════════════════════════

# Cache for artwork file paths to avoid repeated os.path.exists() calls
_artwork_path_cache = {}


def _get_artwork_path(filename):
    """Get artwork path with caching to reduce disk I/O"""
    if filename in _artwork_path_cache:
        return _artwork_path_cache[filename]

    genre_path = os.path.join(control.OTAKU_GENRE_PATH, filename)
    art_path = os.path.join(control.OTAKU_ICONS_PATH, filename)
    result = genre_path if os.path.exists(genre_path) else art_path
    _artwork_path_cache[filename] = result
    return result


def allocate_item(name, url, isfolder, isplayable, cm, image='', info=None, fanart=None, poster=None, landscape=None, banner=None, clearart=None, clearlogo=None):
    if image and '/' not in image:
        image = _get_artwork_path(image)
    if fanart and not isinstance(fanart, list) and '/' not in fanart:
        fanart = _get_artwork_path(fanart)
    if poster and '/' not in poster:
        poster = _get_artwork_path(poster)
    return {
        'isfolder': isfolder,
        'isplayable': isplayable,
        'name': name,
        'url': url,
        'info': info,
        'cm': cm,
        'image': {
            'poster': poster,
            'icon': image,
            'thumb': image,
            'fanart': fanart,
            'landscape': landscape,
            'banner': banner,
            'clearart': clearart,
            'clearlogo': clearlogo
        }
    }


# ═══════════════════════════════════════════════════════════════════════════
#  Search History & URL Mappings
# ═══════════════════════════════════════════════════════════════════════════

def get_format_to_url_mappings():
    format_to_url = {
        'anime': 'search_anime/',
        'tv_show': 'search_tv_show/',
        'movie': 'search_movie/',
        'tv_short': 'search_tv_short/',
        'special': 'search_special/',
        'ova': 'search_ova/',
        'ona': 'search_ona/',
        'music': 'search_music/'
    }

    format_to_url_2 = {
        'anime': 'clear_search_history_anime',
        'tv_show': 'clear_search_history_tv_show',
        'movie': 'clear_search_history_movie',
        'tv_short': 'clear_search_history_tv_short',
        'special': 'clear_search_history_special',
        'ova': 'clear_search_history_ova',
        'ona': 'clear_search_history_ona',
        'music': 'clear_search_history_music'
    }

    return format_to_url, format_to_url_2


def parse_history_view(res, cm):
    from urllib.parse import quote
    format = control.getSetting('format')
    format_to_url, _ = get_format_to_url_mappings()

    url = format_to_url.get(format) or format_to_url['anime']
    encoded_res = quote(res, safe='')
    return allocate_item(res, f'{url}{encoded_res}', True, False, cm, 'search.png', {})


def search_history(search_array, format):
    cm = [('Remove from Item', 'remove_search_item'), ("Edit Search Item...", "edit_search_item")]
    format_to_url, format_to_url_2 = get_format_to_url_mappings()

    result = [allocate_item("New Search", format_to_url.get(format), True, False, [], 'new_search.png', {})]
    mapfun = partial(parse_history_view, cm=cm)
    result.append(allocate_item("Clear Search History...", format_to_url_2.get(format), False, False, [], 'clear_search_history.png', {}))
    result += list(map(mapfun, search_array))
    return result


def parse_view(base, isfolder, isplayable, dub=False):
    if control.getBool('divflavors.showdub') and dub:
        base['name'] += ' [COLOR blue](Dub)[/COLOR]'
        base['info']['title'] = base['name']
    poster = base.get("poster") or base["image"]
    parsed_view = allocate_item(base["name"], base["url"], isfolder, isplayable, [], base["image"], base["info"], fanart=base.get("fanart"), poster=poster, landscape=base.get("landscape"), banner=base.get("banner"), clearart=base.get("clearart"), clearlogo=base.get("clearlogo"))
    if control.getBool('divflavors.dubonly') and not dub:
        parsed_view = None
    return parsed_view


# ═══════════════════════════════════════════════════════════════════════════
#  Season Detection
# ═══════════════════════════════════════════════════════════════════════════

_CJK_NUMERALS = '一二三四五六七八九十'
_SEASON_PATTERNS = (
    r'season[\s._-]*(\d{1,2})\b',                        # Season 2, Season2
    r'\b(\d{1,2})(?:st|nd|rd|th)[\s._-]+season\b',        # 2nd Season
    r'(?<![a-z0-9])s(\d{1,2})(?![a-z0-9])',                # S2, S02
    r'第\s*(\d{1,2})\s*[期季]',                           # 第2期
    rf'第\s*([{_CJK_NUMERALS}])\s*[期季]',                 # 第二季
)
_SEASON_TOKEN_RE = re.compile('|'.join(
    (r'(?:\b\d{1,2}(?:st|nd|rd|th)[\s._-]+season\b)',
     r'(?:\bseason[\s._-]*\d{0,2}\b)',
     r'(?:(?<![a-z0-9])s\d{1,2}(?![a-z0-9]))')
), re.IGNORECASE)
_PART_TOKEN_RE = re.compile(r'\b\d{1,2}(?:st|nd|rd|th)[\s._-]+(?:part|cour)\b|\b(?:part|cour)[\s._-]*\d{1,2}\b', re.IGNORECASE)
# A trailing uppercase numeral marks a sequel ("Overlord III"); V and X are skipped as too ambiguous.
_ROMAN_SEASONS = {'II': 2, 'III': 3, 'IV': 4, 'VI': 6, 'VII': 7, 'VIII': 8, 'IX': 9}
_ROMAN_SEASON_RE = re.compile(r'(?<!\bPart )(?<!\bpart )(?<=\s)(II|III|IV|VI|VII|VIII|IX)(?=\s*(?:\(.*\))?$)')
_CONTINUATION_RE = re.compile(r'\b(?:part|cour)[\s._-]*([2-9])\b|\b([2-9])(?:nd|rd|th)[\s._-]+(?:part|cour)\b', re.IGNORECASE)
_TITLE_STOP_WORDS = {'season', 'anime', 'series', 'movie', 'special', 'part'}
_MAX_SEARCH_TITLES = 6


def _mapped_season(mal_id):
    meta_ids = database.get_mappings(mal_id, 'mal_id')
    thetvdb_season = meta_ids.get('thetvdb_season') if meta_ids else None
    if thetvdb_season:
        if thetvdb_season == '0' or thetvdb_season == 'a':
            return 1
        return int(thetvdb_season)
    return None


def _parse_season(titles_list, roman=True):
    """Read a season from titles. Returns (season, source).

    source is 'title' for an explicit season marker, or 'default' when nothing
    trustworthy was found, including a bare trailing number ("Kaiju No. 8").
    roman=False ignores Roman numerals, which are often part of the name ("Lupin III").
    """
    titles = [title for title in titles_list if title]
    for pattern in _SEASON_PATTERNS:
        for title in titles:
            match = re.search(pattern, title, re.IGNORECASE)
            if match:
                value = match.group(1)
                season = _CJK_NUMERALS.index(value) + 1 if value in _CJK_NUMERALS else int(value)
                if 1 <= season <= 10:
                    return season, 'title'

    for title in titles if roman else []:
        match = _ROMAN_SEASON_RE.search(title)
        if match:
            return _ROMAN_SEASONS[match.group(1)], 'title'

    if not any(' part ' in title.lower() or ' cour ' in title.lower() for title in titles):
        for title in titles:
            match = re.search(r'\s(\d+)$', title)
            if match and 1 <= int(match.group(1)) <= 10:
                return int(match.group(1)), 'default'
    return 1, 'default'


def get_season(titles_list, mal_id):
    mapped = _mapped_season(mal_id)
    if mapped is not None:
        return mapped
    return _parse_season(titles_list)[0]


def _fetch_anizip_summary(mal_id):
    from resources.lib.indexers import anizip
    try:
        data = anizip.ANIZIPAPI().get_anime_info(mal_id)
    except Exception as e:
        control.log(f'ani.zip lookup failed for {mal_id}: {e}', 'warning')
        return None
    if not data:
        return None

    episodes = data.get('episodes') or {}
    numbers = sorted(int(number) for number in episodes if number.isdigit())
    first = episodes[str(numbers[0])] if numbers else {}
    last = episodes[str(numbers[-1])] if numbers else {}
    season = first.get('seasonNumber')
    episode_number = first.get('episodeNumber')
    absolute_number = first.get('absoluteEpisodeNumber')
    offset = 0
    if isinstance(episode_number, int) and isinstance(absolute_number, int) and absolute_number > episode_number:
        offset = absolute_number - episode_number

    titles = data.get('titles') or {}
    return {
        'season': season if isinstance(season, int) and season > 0 else None,
        'offset': offset,
        'last_season': last.get('seasonNumber'),
        'last_episode': last.get('episodeNumber'),
        'titles': [titles[key] for key in ('x-jat', 'en') if titles.get(key)],
        'tvdb_id': (data.get('mappings') or {}).get('thetvdb_id'),
    }


def get_anizip_summary(mal_id):
    return database.get(_fetch_anizip_summary, 24, mal_id, key='anizip_summary') or {}


# MAL types that count as a series season; MAL lists AniList's TV_SHORT as TV.
_SERIES_TYPES = ('TV', 'ONA')


def _mal_data(path):
    """'data' of a Jikan-compatible MAL API response, or None when the request failed."""
    from resources.lib.ui import client
    response = client.get(f'{control.MAL_API_BASE_URL}/{path}')
    if not response or not response.ok:
        return None
    return control.safe_json(response).get('data')


def _fetch_prequels(mal_id):
    relations = _mal_data(f'anime/{mal_id}/relations')
    if relations is None:
        return None  # not cached, so it is retried
    return [entry['mal_id'] for relation in relations if relation.get('relation') == 'Prequel'
            for entry in relation.get('entry') or [] if entry.get('type') == 'anime' and entry.get('mal_id')]


def get_prequels(mal_id):
    """MAL IDs of a show's prequels, from MAL's own relations.

    MAL rather than AniList: AniList splits parts and seasons into entries that don't
    line up with MAL's, and every other ID and episode number in Otaku is MAL's.
    """
    return database.get(_fetch_prequels, 24, mal_id, key='mal_prequels') or []


def _fetch_prequel(mal_id):
    try:
        for prequel_id in get_prequels(mal_id):
            anime = _mal_data(f'anime/{prequel_id}')
            if anime is None:
                return None
            if anime.get('type') in _SERIES_TYPES:
                return {'mal_id': prequel_id, 'episodes': anime.get('episodes')}
    except Exception as e:
        control.log(f'Prequel lookup failed for {mal_id}: {e}', 'warning')
        return None
    return {}  # no series prequel; cached like a found one


def get_prequel(mal_id):
    return database.get(_fetch_prequel, 24, mal_id, key='mal_prequel') or {}


def continuation_offset(mal_id, titles):
    """Where the prequel of a 'Part 2' or '2nd Cour' entry ends. Returns (season, episodes).

    season is the prequel's TVDB season, or None when unknown. episodes is 0 when this
    is not a continuation.
    """
    if not any(title and _CONTINUATION_RE.search(title) for title in titles):
        return None, 0
    prequel = get_prequel(mal_id)
    if not prequel:
        return None, 0
    summary = get_anizip_summary(prequel['mal_id'])
    if summary.get('last_episode'):
        return summary.get('last_season'), summary['last_episode']
    return None, prequel.get('episodes') or 0


def resolve_season(titles_list, mal_id):
    """Best known season for a show. Returns (season, source).

    source says how far the value can be trusted: 'mapping' and 'anizip' are
    TVDB-backed, 'title' is an explicit season marker in a title, and 'default'
    means nothing was found, so it must not be used to reject releases.
    """
    mapped = _mapped_season(mal_id)
    if mapped is not None:
        return mapped, 'mapping'
    anizip_season = get_anizip_summary(mal_id).get('season')
    if anizip_season:
        return anizip_season, 'anizip'
    return _parse_season(titles_list)


def has_roman_season(title):
    return bool(title and _ROMAN_SEASON_RE.search(title))


def strip_season_tokens(title, parts=False):
    """Remove season markers from a title: 'Foo 2nd Season' -> 'Foo'.

    parts also removes 'Part 2' and '2nd Cour', which many releases keep in their names.
    """
    title = _ROMAN_SEASON_RE.sub(' ', _SEASON_TOKEN_RE.sub(' ', title))
    if parts:
        title = _PART_TOKEN_RE.sub(' ', title)
    return re.sub(r'\s+', ' ', title).strip(' -:')


def _clean_search_title(title):
    title = title.replace('×', ' x ')
    title = re.sub(r'[|()"~*!^-]', ' ', title)
    return re.sub(r'\s+', ' ', title).strip()


def _is_searchable_title(title):
    letters = [char for char in title if char.isalpha()]
    # Short forms such as "OP TV" match unrelated releases
    if len(title.replace(' ', '')) < 6 or not letters or title.lower() in _TITLE_STOP_WORDS:
        return False
    return sum(char.isascii() for char in letters) / len(letters) >= 0.8


def get_search_titles(mal_id, kodi_meta):
    """Alternate titles for text searches, most trusted first."""
    mapping = database.get_mappings(mal_id, 'mal_id') or {}
    primary = [kodi_meta.get('name'), kodi_meta.get('ename')]
    candidates = [mapping.get('mal_title')]
    candidates += get_anizip_summary(mal_id).get('titles', [])
    candidates += kodi_meta.get('synonyms') or []

    titles = {}
    for candidate in primary:
        if candidate:
            titles.setdefault(candidate.lower(), _clean_search_title(candidate))
    for candidate in candidates:
        title = _clean_search_title(candidate) if candidate else ''
        if _is_searchable_title(title):
            titles.setdefault(title.lower(), title)
    return list(titles.values())[:_MAX_SEARCH_TITLES]


def get_source_context(mal_id, kodi_meta, stored_season, episode):
    """Season and search hints for a scrape. Returns (season, hints).

    Runs on every scrape, so a season stored wrongly in the past corrects itself.
    """
    titles = get_search_titles(mal_id, kodi_meta)
    season, source = resolve_season(titles, mal_id)
    if source == 'default' and stored_season and stored_season > 1:
        # The indexer saw more titles than are stored here
        season, source = stored_season, 'title'

    summary = get_anizip_summary(mal_id)
    offset = summary.get('offset')
    season_episode = None
    if not offset:
        # TVDB often keeps a split cour in one season, so groups release Part 2 episode 4 as S01E17
        prequel_season, continuation = continuation_offset(mal_id, titles)
        if prequel_season and source in ('title', 'default'):
            season, source = prequel_season, 'anizip'
        if continuation and prequel_season in (None, season):
            offset = continuation
            season_episode = int(episode) + continuation

    if stored_season and stored_season != season and source != 'default':
        control.log(f'Correcting stored season {stored_season} -> {season} for {mal_id} ({source})')
        database.update_show_season(mal_id, season)
    hints = {
        'titles': titles,
        'season_source': source,
        'absolute_episode': int(episode) + offset if offset else None,
        'season_episode': season_episode,
        'tvdb_id': summary.get('tvdb_id'),
    }
    if source in ('mapping', 'anizip'):
        # TVDB can keep later parts in an earlier season while releases say "3rd Season".
        # Only a higher title season: a lower one ("Gintama Season 2" = TVDB S5) is an older TVDB season
        title_season, title_source = _parse_season(titles, roman=False)
        if title_source == 'title' and title_season > season:
            hints['alt_season'] = title_season
    return season, hints


# ═══════════════════════════════════════════════════════════════════════════
#  Parallel Helpers
# ═══════════════════════════════════════════════════════════════════════════

def format_time(seconds):
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)

    return f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}"


def parallel_fetch(requests_list, max_workers=None, timeout=30):
    """
    Execute multiple HTTP requests in parallel using threading.

    Args:
        requests_list: List of dicts with keys: 'func', 'args' (tuple), 'kwargs' (dict)
        max_workers: Max number of concurrent threads (default: control.max_threads)
        timeout: Timeout for all requests combined (default: 30s, set to None for no timeout)

    Returns:
        List of results in same order as requests_list

    Example:
        requests = [
            {'func': client.get, 'args': (url1,), 'kwargs': {'headers': headers}},
            {'func': client.get, 'args': (url2,), 'kwargs': {'timeout': 10}}
        ]
        results = parallel_fetch(requests)
    """
    if max_workers is None:
        max_workers = control.max_threads

    def execute_request(request):
        try:
            func = request['func']
            args = request.get('args', ())
            kwargs = request.get('kwargs', {})
            return func(*args, **kwargs)
        except Exception as e:
            control.log(f"Parallel request error: {str(e)}")
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        # Submit all tasks and maintain order with a dict mapping futures to original index
        future_to_index = {executor.submit(execute_request, req): idx for idx, req in enumerate(requests_list)}

        # Create a results list to maintain order
        results = [None] * len(requests_list)

        # Collect results as they complete (true parallel execution)
        # No timeout on as_completed since individual requests might take a while
        for future in concurrent.futures.as_completed(future_to_index):
            idx = future_to_index[future]
            try:
                results[idx] = future.result()
            except Exception as e:
                control.log(f"Parallel request failed: {str(e)}")
                results[idx] = None

    return results


def parallel_process(items, process_func, max_workers=None):
    """
    Process multiple items in parallel using threading.

    Args:
        items: List of items to process
        process_func: Function to apply to each item
        max_workers: Max number of concurrent threads (default: control.max_threads)

    Returns:
        List of results in same order as items

    Example:
        slugs = ['slug1', 'slug2', 'slug3']
        results = parallel_process(slugs, lambda slug: scraper._process(slug))
    """
    if max_workers is None:
        max_workers = control.max_threads
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        results = list(executor.map(process_func, items))
    return results
