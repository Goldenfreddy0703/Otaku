import datetime
import json
import os
import re
import threading
import time
from html import unescape

from resources.lib.ui import client, database, control, utils
from resources.lib.endpoints import mdblist, anilist

BASE_URL = "https://animeschedule.net/api/v3"
WEBSITE_URL = "https://animeschedule.net"

# Bump when the cached calendar format changes, so caches written by older versions are refetched
CACHE_VERSION = 2

# Show details (MAL ID, description, genres, ...) rarely change, so each show is fetched once and reused
DETAILS_MAX_AGE = 14 * 86400
# Shows AnimeSchedule hasn't linked to MAL yet are checked again sooner
UNLINKED_RETRY_AGE = 6 * 3600
# Shows that left the calendar are dropped from the details cache after this long
DETAILS_KEEP_AGE = 60 * 86400
DETAIL_KEYS = ('route', 'episodes', 'status', 'genres', 'studios', 'description', 'websites', 'stats')

# A calendar fetched with some shows missing (e.g. rate limited) is retried after this long
INCOMPLETE_CACHE_AGE = 600
# The service refreshes the calendar in the background once it's this old (it expires at 24 hours)
REFRESH_AGE = 20 * 3600

# The API token's rate limit (120 requests a minute) is shared by everyone using it, so lookups
# stop while fewer than this many requests are left and the rest wait for the next refresh
RATE_LIMIT_RESERVE = 20
ROUTE_WORKERS = 8
SEASON_PAGES_MIN_MISSING = 10
MAX_SEASON_PAGES = 10


def _read_json(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    """Write through a temp file, so the service and the add-on never see a half-written file"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.{os.getpid()}.{threading.get_ident()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as e:
        control.log(f"AnimESchedule: Error saving {os.path.basename(path)}: {str(e)}", "error")


class AnimeScheduleCalendar:
    """
    Fetches anime calendar data from AnimeSchedule.net API
    Filters and enriches data with MAL IDs and airing information
    Uses Bearer token authentication for timetables endpoints
    """

    def __init__(self):
        """Initialize with API credentials from database"""
        self.api_info = database.get_info('AnimeSchedule')
        if not self.api_info:
            control.log("AnimeSchedule API info not found in database", "error")
            self.token = None
        else:
            # Use 'client_secret' as the Bearer token
            self.token = self.api_info.get('client_secret')

        # Cache file paths
        self.cache_file = control.animeschedule_calendar_json
        self.details_file = os.path.join(os.path.dirname(self.cache_file), 'animeschedule_details.json')

        # Rate limit state from the last response (shared by everyone using the token)
        self._rate_remaining = None
        self._rate_reset = 0

        # Cache duration in seconds (default: 24 hours)
        self.cache_duration = 86400  # 24 hours

    @staticmethod
    def _anime_season(month):
        """Anime season for a month: Winter is Jan-Mar, Spring Apr-Jun, Summer Jul-Sep, Fall Oct-Dec"""
        return ('winter', 'spring', 'summer', 'fall')[(month - 1) // 3]

    def _headers(self):
        """AnimeSchedule only includes website links (MAL, AniList, ...) for requests with the API token"""
        return {'Authorization': f'Bearer {self.token}'} if self.token else {}

    def get_calendar_data(self, days=7, types=['sub', 'dub', 'raw'], force_refresh=False):
        """
        Calendar for the current week, built from:
        1. The timetables (one request per release type, refreshed daily)
        2. Show details (MAL ID, description, genres, ...) kept per show in a details cache,
           so only shows not seen before (or due a refresh) are fetched
        3. Ratings, fetched once per refresh and stored with the calendar

        A failed refresh never replaces a good calendar: if the timetables can't be fetched,
        the last saved calendar is returned even when it's out of date.

        Args:
            days (int): Kept for compatibility, the timetables always cover the current week
            types (list): Release types to fetch ['sub', 'dub', 'raw']
            force_refresh (bool): If True, bypass the calendar cache (show details stay cached)

        Returns:
            list: Anime airing data with enriched information
        """
        try:
            if not force_refresh:
                cached_data = self._load_cache()
                if cached_data is not None:
                    control.log("AnimESchedule: Using cached calendar data", "info")
                    return cached_data

            control.log("AnimESchedule: Fetching fresh calendar data", "info")

            if not self.token:
                control.log("AnimESchedule token not found, cannot fetch timetables", "warning")
                return self._load_cache(allow_stale=True) or []

            today = datetime.datetime.now()
            # Timetables use the ISO week (and its year); seasons use the calendar year
            iso_year, week = today.isocalendar()[0], today.isocalendar()[1]
            season = self._anime_season(today.month)

            # STEP 1: Timetables
            timetable_results = utils.parallel_fetch([
                {'func': self._fetch_timetable, 'args': (release_type, iso_year, week), 'kwargs': {}}
                for release_type in types
            ])
            fetched_types = [t for t, res in zip(types, timetable_results) if res is not None]
            if not fetched_types:
                control.log("AnimESchedule: Timetables unavailable, keeping the last calendar", "warning")
                return self._load_cache(allow_stale=True) or []

            all_timetable_anime = []
            for release_type, anime_data in zip(types, timetable_results):
                for anime in anime_data or []:
                    all_timetable_anime.append({'route': anime.get('route'), 'type': release_type, 'data': anime})
            unique_routes = {entry['route'] for entry in all_timetable_anime if entry['route']}
            control.log(f"AnimESchedule: Found {len(unique_routes)} unique anime from timetables", "info")

            # STEP 2: Show details, fetching only the shows that aren't cached yet
            details = self._load_details()
            missing = {route for route in unique_routes if not self._details_fresh(details.get(route))}
            control.log(f"AnimESchedule: {len(unique_routes) - len(missing)}/{len(unique_routes)} shows cached, fetching {len(missing)}", "info")
            if missing:
                self._fetch_details(missing, details, today.year, season)
            control.log(f"AnimESchedule: Total enriched {len([r for r in unique_routes if r in details])}/{len(unique_routes)} "
                        f"(rate limit left: {self._rate_remaining})", "info")

            # STEP 3: Combine the release types of each show
            anime_by_route = {}
            for timetable_entry in all_timetable_anime:
                route = timetable_entry['route']
                raw_anime = timetable_entry['data']

                if route not in anime_by_route:
                    enriched_data = (details.get(route) or {}).get('data')
                    mal_id = self._extract_mal_id(enriched_data) if enriched_data else None

                    anime_by_route[route] = {
                        'route': route,
                        'mal_id': mal_id,
                        'title': raw_anime.get('title'),
                        'romaji': raw_anime.get('romaji'),
                        'english': raw_anime.get('english'),
                        'native': raw_anime.get('native'),
                        'image': self._get_image_url(raw_anime, mal_id),
                        'total_episodes': enriched_data.get('episodes') if enriched_data else None,
                        'status': enriched_data.get('status') if enriched_data else None,
                        'airing_status': raw_anime.get('airingStatus'),
                        'length_min': raw_anime.get('lengthMin'),
                        'is_donghua': raw_anime.get('donghua', False),
                        'media_types': [m['name'] for m in raw_anime.get('mediaTypes', [])],
                        'genres': [g['name'] for g in enriched_data.get('genres') or []] if enriched_data else [],
                        'studios': [s['name'] for s in enriched_data.get('studios') or []] if enriched_data else [],
                        'description': enriched_data.get('description') if enriched_data else None,
                        'websites': enriched_data.get('websites') or {} if enriched_data else {},
                        'stats': enriched_data.get('stats') or {} if enriched_data else {},
                        'streams': raw_anime.get('streams', []),
                        'releases': {}
                    }

                anime_by_route[route]['releases'][timetable_entry['type']] = {
                    'episode_number': raw_anime.get('episodeNumber'),
                    'episode_date': raw_anime.get('episodeDate'),
                }

            result = list(anime_by_route.values())

            # Missing descriptions (AniList/Jikan) and ratings at the same time. Shows already checked for a
            # description are skipped until their details are refetched.
            needs_description = [
                anime for anime in result
                if not self._has_description(anime.get('description'))
                and not (details.get(anime['route']) or {}).get('description_checked')
            ]
            _, ratings_ok = utils.parallel_fetch([
                {'func': self._enrich_missing_descriptions, 'args': (needs_description,), 'kwargs': {}},
                {'func': self._attach_ratings, 'args': (result,), 'kwargs': {}},
            ], max_workers=2)
            for anime in needs_description:
                entry = details.get(anime['route'])
                if entry:
                    entry['description_checked'] = True
                    if self._has_description(anime.get('description')):
                        entry['data']['description'] = anime['description']
            self._save_details(details)

            complete = (len(fetched_types) == len(types) and ratings_ok
                        and all(route in details for route in unique_routes))
            mal_id_count = len([a for a in result if a.get('mal_id')])
            control.log(f"AnimESchedule: Returned {len(result)} anime with {mal_id_count} MAL IDs{'' if complete else ' (incomplete, retrying soon)'}", "info")

            self._save_cache(result, week=week, complete=complete)
            return result

        except Exception as e:
            control.log(f"Error fetching AnimeSchedule calendar: {str(e)}", "error")
            return self._load_cache(allow_stale=True) or []

    def _details_fresh(self, entry):
        """A cached show is reused until it's DETAILS_MAX_AGE old, or UNLINKED_RETRY_AGE when it has no MAL link yet"""
        if not entry:
            return False
        max_age = DETAILS_MAX_AGE if self._extract_mal_id(entry.get('data') or {}) else UNLINKED_RETRY_AGE
        return time.time() - entry.get('fetched', 0) < max_age

    def _fetch_details(self, missing, details, year, season):
        """
        Fetch details for the shows in `missing` and store them in `details`.
        The season pages cover most shows in a few requests; the rest are fetched one by one.
        Both send the API token (needed for the MAL links), and the token's rate limit is shared
        by everyone using it, so lookups stop when it runs low and the rest wait for the next refresh.
        """
        now = time.time()
        remaining = set(missing)

        def store(anime):
            route = anime.get('route') if isinstance(anime, dict) else None
            if route in remaining:
                details[route] = {'fetched': now, 'data': {k: anime[k] for k in DETAIL_KEYS if k in anime}}
                remaining.discard(route)

        # Season pages are worth it when several shows are missing (e.g. a new season)
        if len(remaining) >= SEASON_PAGES_MIN_MISSING:
            first = self._fetch_season_page(year, season, 1)
            if first:
                for anime in first.get('anime', []):
                    store(anime)
                per_page = len(first.get('anime', [])) or 1
                pages = min(-(-int(first.get('totalAmount') or 0) // per_page), MAX_SEASON_PAGES)
                if pages > 1 and remaining:
                    results = utils.parallel_fetch([
                        {'func': self._fetch_season_page, 'args': (year, season, page), 'kwargs': {}}
                        for page in range(2, pages + 1)
                    ], max_workers=ROUTE_WORKERS)
                    for page_data in results:
                        for anime in (page_data or {}).get('anime', []):
                            store(anime)
            control.log(f"AnimESchedule: Season pages covered {len(missing) - len(remaining)}/{len(missing)}", "info")

        # The rest one by one (shows from earlier seasons, specials, ...), with one retry pass
        for attempt in range(2):
            if not remaining or not self._rate_limit_ok():
                break
            if attempt:
                time.sleep(1)
            routes = sorted(remaining)
            results = utils.parallel_fetch([
                {'func': self._search_anime_by_route, 'args': (route,), 'kwargs': {}}
                for route in routes
            ], max_workers=ROUTE_WORKERS)
            for result in results:
                store(result)

        if remaining:
            control.log(f"AnimESchedule: {len(remaining)} shows not fetched, retrying on the next refresh", "info")

    def _attach_ratings(self, anime_list):
        """Fetch MDBList and AniList ratings once per refresh and keep them with the calendar.
        Returns False when neither source answered, so the calendar is fetched again soon."""
        mal_ids = [anime['mal_id'] for anime in anime_list if anime.get('mal_id')]
        if not mal_ids:
            return True
        ratings_map, anilist_ratings_map = [r or {} for r in utils.parallel_fetch([
            {'func': mdblist.get_ratings_for_mal_ids, 'args': (mal_ids,), 'kwargs': {}},
            {'func': anilist.get_anilist_ratings_for_mal_ids, 'args': (mal_ids,), 'kwargs': {}},
        ], max_workers=2)]
        for anime in anime_list:
            mal_id = anime.get('mal_id')
            if mal_id:
                anime['ratings'] = ratings_map.get(mal_id) or {}
                anime['anilist_ratings'] = anilist_ratings_map.get(mal_id) or {}
        return bool(ratings_map or anilist_ratings_map)

    @staticmethod
    def _has_description(description):
        if not description:
            return False
        if not isinstance(description, str):
            return True
        normalized = description.strip().lower()
        if not normalized:
            return False
        return normalized not in ('no synopsis', 'no description', 'not available')

    def _enrich_missing_descriptions(self, anime_list):
        """Populate missing calendar descriptions using AniList first, then Jikan fallback."""
        if not anime_list:
            return

        missing_indexes = []
        by_mal = {}

        for idx, anime in enumerate(anime_list):
            if self._has_description(anime.get('description')):
                continue
            missing_indexes.append(idx)

            mal_id = control.safe_call(int, anime.get('mal_id'))
            if mal_id:
                by_mal.setdefault(mal_id, []).append(idx)

        if not missing_indexes:
            return

        anilist_api = anilist.Anilist()
        filled_count = 0

        # Pass 1: AniList bulk by MAL IDs
        if by_mal:
            synopsis_by_mal = control.safe_call(anilist_api.get_synopsis_by_mal_ids, list(by_mal.keys()), default={}) or {}
            for mal_id, synopsis in synopsis_by_mal.items():
                if not self._has_description(synopsis):
                    continue
                for idx in by_mal.get(int(mal_id), []):
                    if not self._has_description(anime_list[idx].get('description')):
                        anime_list[idx]['description'] = synopsis
                        filled_count += 1

        # Pass 2: Jikan fallback for MAL IDs still missing
        fallback_mal_ids = []
        for idx in missing_indexes:
            if self._has_description(anime_list[idx].get('description')):
                continue
            mal_id = control.safe_call(int, anime_list[idx].get('mal_id'))
            if mal_id:
                fallback_mal_ids.append(mal_id)

        fallback_mal_ids = list(dict.fromkeys(fallback_mal_ids))
        if fallback_mal_ids:
            from resources.lib.indexers.jikanmoe import JikanAPI
            jikan_api = JikanAPI()
            requests = [
                {
                    'func': database.get,
                    'args': (jikan_api.get_anime_synopsis, 24, mal_id),
                    'kwargs': {}
                }
                for mal_id in fallback_mal_ids
            ]
            fallback_results = utils.parallel_fetch(requests, max_workers=3)
            fallback_map = {
                mal_id: synopsis
                for mal_id, synopsis in zip(fallback_mal_ids, fallback_results)
                if self._has_description(synopsis)
            }
            for mal_id, synopsis in fallback_map.items():
                for idx in by_mal.get(mal_id, []):
                    if not self._has_description(anime_list[idx].get('description')):
                        anime_list[idx]['description'] = synopsis
                        filled_count += 1

        control.log(f"AnimESchedule: Synopsis enrichment filled {filled_count} entries", "info")

    def _load_cache(self, allow_stale=False):
        """
        Load the calendar cache.

        Returns:
            list: Cached anime data, or None when there is no cache or it needs a refresh
                  (expired, from another week, from an incomplete fetch that's due a retry,
                  or written by an older version). With allow_stale, any readable cache is returned.
        """
        try:
            cache_data = _read_json(self.cache_file)
            if not cache_data or cache_data.get('version') != CACHE_VERSION:
                return None
            anime_data = cache_data.get('data', [])
            if allow_stale:
                return anime_data

            age = time.time() - cache_data.get('timestamp', 0)
            max_age = self.cache_duration if cache_data.get('complete', True) else INCOMPLETE_CACHE_AGE
            if age > max_age:
                control.log(f"AnimESchedule: Cache expired (age: {int(age)}s)", "debug")
                return None
            if cache_data.get('week') != datetime.datetime.now().isocalendar()[1]:
                control.log("AnimESchedule: Cache is from last week", "debug")
                return None

            control.log(f"AnimESchedule: Cache valid ({len(anime_data)} anime, age: {int(age)}s)", "info")
            return anime_data

        except Exception as e:
            control.log(f"Error loading cache: {str(e)}", "error")
            return None

    def cache_age(self):
        """Seconds since the calendar was last fetched, or None when there's no usable cache"""
        cache_data = _read_json(self.cache_file)
        if not cache_data or cache_data.get('version') != CACHE_VERSION:
            return None
        if not cache_data.get('complete', True) or cache_data.get('week') != datetime.datetime.now().isocalendar()[1]:
            return None
        return time.time() - cache_data.get('timestamp', 0)

    def _save_cache(self, anime_data, week=None, complete=True):
        """Save calendar data to the cache file with a timestamp"""
        _write_json(self.cache_file, {
            'version': CACHE_VERSION,
            'timestamp': time.time(),
            'week': week,
            'complete': complete,
            'data': anime_data
        })
        control.log(f"AnimESchedule: Saved {len(anime_data)} anime to cache", "info")

    def _load_details(self):
        data = _read_json(self.details_file)
        if not data or data.get('version') != CACHE_VERSION:
            return {}
        # Drop shows that haven't been on the calendar for a while
        cutoff = time.time() - DETAILS_KEEP_AGE
        return {route: entry for route, entry in data.get('shows', {}).items() if entry.get('fetched', 0) > cutoff}

    def _save_details(self, details):
        _write_json(self.details_file, {'version': CACHE_VERSION, 'shows': details})

    def clear_cache(self):
        """Clear the calendar and show details caches"""
        cleared = False
        for path in (self.cache_file, self.details_file):
            try:
                if os.path.exists(path):
                    os.remove(path)
                    cleared = True
            except Exception as e:
                control.log(f"Error clearing cache: {str(e)}", "error")
        if cleared:
            control.log("AnimESchedule: Cache cleared", "info")
        return cleared

    def _get(self, url, params=None, timeout=10):
        """GET with the API token, noting the shared rate limit from the response headers"""
        response = client.get(url, params=params, headers=self._headers(), timeout=timeout)
        headers = getattr(response, 'headers', None) or {}
        remaining = control.safe_call(int, headers.get('X-Ratelimit-Remaining'))
        if remaining is not None:
            self._rate_remaining = remaining
            self._rate_reset = control.safe_call(float, headers.get('X-Ratelimit-Reset'), default=0)
        return response

    def _rate_limit_ok(self):
        """False when the shared token budget is nearly used up for this minute"""
        if self._rate_remaining is None or time.time() > self._rate_reset:
            return True
        return self._rate_remaining > RATE_LIMIT_RESERVE

    def _fetch_timetable(self, release_type, year, week):
        """
        Fetch the timetable for one release type

        Args:
            release_type (str): 'sub', 'dub', or 'raw'
            year (int): ISO year
            week (int): ISO week number (1-53)

        Returns:
            list: Anime data for the week, or None on error
        """
        try:
            response = self._get(f"{BASE_URL}/timetables/{release_type}", params={'year': year, 'week': week})
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, list):
                    return data
            control.log(f"Failed to fetch {release_type} timetable: {response.status_code}", "error")
            return None

        except Exception as e:
            control.log(f"Error in _fetch_timetable: {str(e)}", "error")
            return None

    def _fetch_season_page(self, year, season, page):
        """
        Fetch one page of the season's ongoing anime

        Returns:
            dict: {'page', 'totalAmount', 'anime': [...]}, or None on error
        """
        if not self._rate_limit_ok():
            return None
        try:
            response = self._get(f"{BASE_URL}/anime", params={
                'year': year,
                'seasons': season,
                'airing-statuses': 'ongoing',
                'page': page
            })
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict):
                    return data
            return None

        except Exception as e:
            control.log(f"Error fetching season anime page {page}: {str(e)}", "debug")
            return None

    def _search_anime_by_route(self, route):
        """
        Fetch one anime by its route slug

        Returns:
            dict: Anime data if found, None otherwise (including when the rate limit is low)
        """
        if not self._rate_limit_ok():
            return None
        try:
            response = self._get(f"{BASE_URL}/anime/{route}", timeout=6)
            if response.status_code == 200:
                data = response.json()
                if data and isinstance(data, dict):
                    return data
        except Exception as e:
            control.log(f"Error fetching route {route}: {str(e)}", "debug")
        return None

    def _extract_mal_id(self, anime):
        """Extract MAL ID from anime data"""
        # Check websites.mal link for MAL ID
        websites = anime.get('websites') or {}
        mal_link = websites.get('mal') or ''

        if mal_link:
            # Extract from URL like "myanimelist.net/anime/5114/Title"
            parts = mal_link.split('/anime/')
            if len(parts) > 1:
                mal_id_str = parts[1].split('/')[0]
                return control.safe_call(int, mal_id_str)

        return None

    def _get_image_url(self, anime, mal_id=None):
        """
        Get image URL from AnimESchedule - fast and reliable
        No validation needed, Kodi handles 404s gracefully
        """
        image_route = anime.get('imageVersionRoute')
        if image_route:
            return f"https://img.animeschedule.net/production/assets/public/img/{image_route}"
        return None

    def _clean_html(self, text):
        """
        Clean HTML tags and decode HTML entities from text
        Converts HTML formatting to Kodi formatting tags

        Args:
            text (str): Text with HTML tags/entities

        Returns:
            str: Cleaned text with Kodi formatting
        """
        if not text:
            return ''

        # Decode HTML entities first (&#39; -> ', &amp; -> &, etc.)
        text = unescape(text)

        # Convert HTML formatting to Kodi formatting (following maintainer pattern)
        text = text.replace('<i>', '[I]').replace('</i>', '[/I]')
        text = text.replace('<b>', '[B]').replace('</b>', '[/B]')
        text = text.replace('<br>', '[CR]').replace('<br/>', '[CR]').replace('<br />', '[CR]')

        # Remove remaining HTML tags
        text = re.sub(r'<[^>]+>', '', text)

        # Add space after period if missing (e.g., "Monogatari.Sato" -> "Monogatari. Sato")
        text = re.sub(r'\.([A-Z])', r'. \1', text)

        # Clean up extra whitespace but preserve [CR] line breaks
        text = re.sub(r'[ \t]+', ' ', text)
        text = text.replace('\n', '').strip()

        return text

    def format_for_anichart(self, anime_list):
        """
        Transform enriched anime data into Anichart display format

        Args:
            anime_list (list): List of enriched anime entries from get_calendar_data()

        Returns:
            list: List of formatted anime items for Anichart window
        """
        from resources.lib.ui import control

        # Get user's title language preference (0=romaji, 1=english)
        title_lang_pref = control.getInt("titlelanguage")

        formatted_items = []

        for anime in anime_list:
            try:
                # Select title based on user preference
                if title_lang_pref == 1:  # English
                    title = anime.get('english') or anime.get('romaji') or anime.get('title')
                else:  # Romaji (default)
                    title = anime.get('romaji') or anime.get('english') or anime.get('title')

                # Format stats
                stats = anime.get('stats', {})
                score_raw = stats.get('averageScore', 0)
                # API returns score as float64 on 0-100 scale (e.g., 68.753, 97.1)
                # Convert to integer to remove decimals for clean display
                score = int(score_raw) if score_raw else 0
                popularity = stats.get('popularity', 0)
                rank = stats.get('rank', 0)

                # Format genres and studios
                genres = ', '.join(anime.get('genres', []))
                studios = ', '.join(anime.get('studios', []))

                # Format streams/episodes info
                streams = anime.get('streams', [])
                stream_info = self._format_streams(streams)

                # Process all release types
                releases = anime.get('releases', {})

                # RAW release data
                raw_data = releases.get('raw', {})
                raw_ep = raw_data.get('episode_number', 0)
                raw_date = raw_data.get('episode_date', '')
                raw_day = self._format_episode_day(raw_date)
                raw_date_formatted = self._format_episode_date(raw_date)
                raw_time = self._format_episode_time(raw_date)
                raw_countdown = self._format_countdown(raw_date)

                # SUB release data
                sub_data = releases.get('sub', {})
                sub_ep = sub_data.get('episode_number', 0)
                sub_date = sub_data.get('episode_date', '')
                sub_day = self._format_episode_day(sub_date)
                sub_date_formatted = self._format_episode_date(sub_date)
                sub_time = self._format_episode_time(sub_date)
                sub_countdown = self._format_countdown(sub_date)

                # DUB release data
                dub_data = releases.get('dub', {})
                dub_ep = dub_data.get('episode_number', 0)
                dub_date = dub_data.get('episode_date', '')
                dub_day = self._format_episode_day(dub_date)
                dub_date_formatted = self._format_episode_date(dub_date)
                dub_time = self._format_episode_time(dub_date)
                dub_countdown = self._format_countdown(dub_date)

                # Determine primary release (first available: raw > sub > dub)
                primary_ep = raw_ep or sub_ep or dub_ep
                primary_date = raw_date or sub_date or dub_date

                # MDBList ratings, fetched with the calendar (see _attach_ratings)
                mal_id = anime.get('mal_id')
                mdblist_ratings = anime.get('ratings') or {}

                rating_mal = mdblist_ratings.get('mal', 0.0)

                # If MDBList has no MAL rating (0.0), fallback to database score
                if rating_mal == 0.0 and mal_id:
                    db_mapping = database.get_mappings(mal_id, 'mal_id', fallback=False)
                    if db_mapping and db_mapping.get('score'):
                        try:
                            # Round to 1 decimal place (8.64 -> 8.6)
                            rating_mal = round(float(db_mapping.get('score')), 1)
                            # Cap 10.0 scores at 9.9
                            if rating_mal == 10.0:
                                rating_mal = 9.9
                        except (ValueError, TypeError):
                            rating_mal = 0.0

                rating_imdb = mdblist_ratings.get('imdb', 0.0)
                rating_trakt = mdblist_ratings.get('trakt', 0.0)
                rating_tmdb = mdblist_ratings.get('tmdb', 0.0)
                # score_average is already 0-100 scale from MDBList API
                rating_average = mdblist_ratings.get('score_average', 0)

                # Get AniList rating for this anime
                anilist_ratings = anime.get('anilist_ratings') or {}
                # anilist_score is 0-100 scale from AniList API, convert to 0-10 decimal
                anilist_score_raw = anilist_ratings.get('anilist_score', 0)
                rating_anilist = round(anilist_score_raw / 10.0, 1) if anilist_score_raw > 0 else 0.0

                # If MDBList has no average rating, fallback to AniList score (both are 0-100 scale)
                if rating_average == 0 and anilist_score_raw > 0:
                    rating_average = anilist_score_raw

                # Convert 0 or 0.0 ratings to "-" for display
                rating_mal = "-" if rating_mal in (0, 0.0) else str(rating_mal)
                rating_imdb = "-" if rating_imdb in (0, 0.0) else str(rating_imdb)
                rating_trakt = "-" if rating_trakt in (0, 0.0) else str(rating_trakt)
                rating_tmdb = "-" if rating_tmdb in (0, 0.0) else str(rating_tmdb)
                rating_average = "-" if rating_average in (0, 0.0) else f"{rating_average}%"
                rating_anilist = "-" if rating_anilist in (0, 0.0) else str(rating_anilist)

                # Build Anichart item
                anichart_item = {
                    'id': anime.get('mal_id') or anime.get('route'),
                    'release_title': title,
                    'title': title,
                    'romaji': anime.get('romaji', ''),
                    'english': anime.get('english', ''),
                    'native': anime.get('native', ''),
                    'poster': anime.get('image', ''),
                    'plot': self._clean_html(anime.get('description', '')),
                    'genres': genres,
                    'studios': studios,
                    'total_episodes': anime.get('total_episodes', 0),
                    'status': anime.get('status', ''),
                    'airing_status': anime.get('airing_status', ''),
                    'length_min': anime.get('length_min', 0),
                    'media_type': ', '.join(anime.get('media_types', [])),
                    'is_donghua': 'Yes' if anime.get('is_donghua') else 'No',
                    'mal_id': anime.get('mal_id', 0),
                    'route': anime.get('route', ''),
                    # Stats
                    'averageScore': score,
                    'popularity': popularity,
                    'rank': rank,
                    # RAW release
                    'raw_episode': raw_ep,
                    'raw_date': raw_date,
                    'raw_day': raw_day,
                    'raw_date_formatted': raw_date_formatted,
                    'raw_time': raw_time,
                    'raw_countdown': raw_countdown,
                    # SUB release
                    'sub_episode': sub_ep,
                    'sub_date': sub_date,
                    'sub_day': sub_day,
                    'sub_date_formatted': sub_date_formatted,
                    'sub_time': sub_time,
                    'sub_countdown': sub_countdown,
                    # DUB release
                    'dub_episode': dub_ep,
                    'dub_date': dub_date,
                    'dub_day': dub_day,
                    'dub_date_formatted': dub_date_formatted,
                    'dub_time': dub_time,
                    'dub_countdown': dub_countdown,
                    # Primary/default values (for backward compatibility)
                    'episode_number': primary_ep,
                    'episode_date': primary_date,
                    # Streams
                    'streams': stream_info,
                    'websites': str(anime.get('websites', {})),
                    # MDBList Ratings
                    'rating_mal': rating_mal,
                    'rating_imdb': rating_imdb,
                    'rating_trakt': rating_trakt,
                    'rating_tmdb': rating_tmdb,
                    'rating_average': rating_average,
                    # AniList Rating
                    'rating_anilist': rating_anilist,
                }

                formatted_items.append(anichart_item)

            except Exception as e:
                control.log(f"Error formatting anime for Anichart: {str(e)}", "error")
                continue

        return formatted_items

    def _format_episode_day(self, episode_date):
        """
        Format episode day

        Args:
            episode_date (str): ISO format datetime string

        Returns:
            str: Formatted day (e.g., "Thursday")
        """
        if not episode_date or episode_date == '0001-01-01T00:00:00Z':
            return 'TBA'

        try:
            dt = datetime.datetime.fromisoformat(episode_date.replace('Z', '+00:00'))
            # Convert from UTC to user's local timezone
            dt = dt.astimezone()
            return dt.strftime('%A')
        except:
            return episode_date

    def _format_episode_date(self, episode_date):
        """
        Format episode date

        Args:
            episode_date (str): ISO format datetime string

        Returns:
            str: Formatted date (e.g., "06 Nov")
        """
        if not episode_date or episode_date == '0001-01-01T00:00:00Z':
            return 'TBA'

        try:
            dt = datetime.datetime.fromisoformat(episode_date.replace('Z', '+00:00'))
            # Convert from UTC to user's local timezone
            dt = dt.astimezone()
            return dt.strftime('%d %b')
        except:
            return episode_date

    def _format_episode_time(self, episode_date):
        """
        Format episode time

        Args:
            episode_date (str): ISO format datetime string

        Returns:
            str: Formatted time (e.g., "12:00 PM")
        """
        if not episode_date or episode_date == '0001-01-01T00:00:00Z':
            return 'TBA'

        try:
            dt = datetime.datetime.fromisoformat(episode_date.replace('Z', '+00:00'))
            # Convert from UTC to user's local timezone
            dt = dt.astimezone()
            return dt.strftime('%I:%M %p')
        except:
            return episode_date

    def _format_countdown(self, episode_date):
        """
        Calculate countdown to episode release

        Args:
            episode_date (str): ISO format datetime string

        Returns:
            str: Formatted countdown (e.g., "14h 54m" or "Released")
        """
        if not episode_date or episode_date == '0001-01-01T00:00:00Z':
            return 'TBA'

        try:
            # Parse ISO format date
            dt = datetime.datetime.fromisoformat(episode_date.replace('Z', '+00:00'))
            now = datetime.datetime.now(dt.tzinfo)

            # Calculate difference
            diff = dt - now

            if diff.total_seconds() < 0:
                return 'Released'

            # Convert to hours and minutes
            total_minutes = int(diff.total_seconds() / 60)
            hours = total_minutes // 60
            minutes = total_minutes % 60

            if hours > 24:
                days = hours // 24
                hours = hours % 24
                return f"{days}d {hours}h {minutes}m"
            else:
                return f"{hours}h {minutes}m"
        except:
            return 'TBA'

    def _format_streams(self, streams):
        """Format streaming service information"""
        if not streams:
            return 'Not specified'

        stream_names = []
        for stream in streams:
            if isinstance(stream, dict):
                name = stream.get('name') or stream.get('title')
                if name:
                    stream_names.append(name)
            else:
                stream_names.append(str(stream))

        return ', '.join(stream_names) if stream_names else 'Not specified'

    def _calculate_current_episode(self, premier_date, airing_time, total_episodes):
        """
        Calculate the current airing episode based on premier date and airing schedule

        Args:
            premier_date (str): ISO format datetime string of premiere
            airing_time (str): ISO format datetime string of weekly airing time
            total_episodes (int): Total number of episodes

        Returns:
            int: Current episode number, or 0 if not yet aired
        """
        try:
            # Check for invalid/placeholder dates
            if not premier_date or premier_date == '0001-01-01T00:00:00Z':
                return 0
            if not airing_time or airing_time == '0001-01-01T00:00:00Z':
                return 0

            # Parse dates
            premier = datetime.datetime.fromisoformat(premier_date.replace('Z', '+00:00'))
            now = datetime.datetime.now(premier.tzinfo)

            # If hasn't premiered yet
            if now < premier:
                return 0

            # Calculate weeks since premiere
            time_diff = now - premier
            weeks_since_premier = int(time_diff.total_seconds() / (7 * 24 * 60 * 60))

            # Current episode is weeks since premier + 1 (episode 1 airs on week 0)
            current_episode = weeks_since_premier + 1

            # Cap at total episodes if specified
            if total_episodes and total_episodes > 0:
                current_episode = min(current_episode, total_episodes)

            return current_episode

        except Exception as e:
            control.log(f"Error calculating current episode: {str(e)}", "debug")
            return 0

    def get_anime_by_mal_id(self, mal_id):
        """
        Get specific anime's data by MAL ID with calculated current episode

        Args:
            mal_id (int): MyAnimeList ID

        Returns:
            dict: Anime data with airing information and current episode
        """
        try:
            params = {
                "mal-ids": mal_id
            }

            response = client.get(f"{BASE_URL}/anime", params=params, headers=self._headers())

            if response:
                data = response.json()
                anime_list = data.get('anime', [])

                if anime_list:
                    anime = anime_list[0]

                    # Get premiere and airing time for RAW (Japanese release)
                    premier_date = anime.get('premier')
                    jpn_time = anime.get('jpnTime')
                    total_episodes = anime.get('episodes')

                    # Calculate current RAW episode
                    current_episode = self._calculate_current_episode(premier_date, jpn_time, total_episodes)

                    enriched_anime = {
                        'mal_id': mal_id,
                        'route': anime.get('route'),
                        'title': anime.get('title'),
                        'image': self._get_image_url(anime, mal_id),
                        'description': anime.get('description'),
                        'episodes': total_episodes,
                        'current_episode': current_episode,
                        'genres': [g['name'] for g in anime.get('genres', [])],
                        'status': anime.get('status'),
                        'studios': [s['name'] for s in anime.get('studios', [])],
                        'airing_info': {
                            'sub': {
                                'time': anime.get('subTime'),
                                'delayed_from': anime.get('subDelayedFrom'),
                                'delayed_until': anime.get('subDelayedUntil'),
                            },
                            'dub': {
                                'time': anime.get('dubTime'),
                                'delayed_from': anime.get('dubDelayedFrom'),
                                'delayed_until': anime.get('dubDelayedUntil'),
                            },
                            'delay_description': anime.get('delayedDesc'),
                        },
                        'stats': anime.get('stats', {}),
                        'websites': anime.get('websites', {}),
                        'raw_data': anime
                    }

                    return enriched_anime
                else:
                    control.log(f"No anime found for MAL ID: {mal_id}", "warning")
                    return None
            else:
                control.log(f"Failed to fetch anime data for MAL ID: {mal_id}", "error")
                return None

        except Exception as e:
            control.log(f"Error in get_anime_by_mal_id: {str(e)}", "error")
            return None


# Convenience functions for direct usage
def get_calendar(days=7, force_refresh=False):
    """
    Get calendar data for upcoming days

    Args:
        days (int): Number of days to fetch (default: 7)
        force_refresh (bool): If True, bypass cache and fetch fresh data

    Returns:
        list: Anime calendar data
    """
    scheduler = AnimeScheduleCalendar()
    return scheduler.get_calendar_data(days=days, force_refresh=force_refresh)


def clear_calendar_cache():
    """Clear the calendar cache"""
    scheduler = AnimeScheduleCalendar()
    return scheduler.clear_cache()


def get_anime_schedule(mal_id):
    """Get schedule for specific anime by MAL ID"""
    scheduler = AnimeScheduleCalendar()
    return scheduler.get_anime_by_mal_id(mal_id)
