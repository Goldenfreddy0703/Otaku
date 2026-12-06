"""TsukiHime torrent provider.

Data comes from the public read API behind https://tsukihime.org (https://api.tsukihime.org, documented
at /docs). It indexes Nyaa, AnimeTosho and nekoBT releases per anime, and looks a show up by MAL ID
directly, so no title search is needed. It gives the infohash but no seeder counts.
"""
import re

from functools import partial
from resources.lib.debrid import Debrid
from resources.lib.ui import database, source_utils, control, client, utils
from resources.lib.ui.BrowserBase import BrowserBase

_TRACKERS = (
    'http://nyaa.tracker.wf:7777/announce',
    'udp://tracker.opentrackr.org:1337/announce',
    'udp://open.stealth.si:80/announce',
    'udp://exodus.desync.com:6969/announce',
)
_HASH_RE = re.compile(r'^(?:[0-9a-fA-F]{40}|[A-Za-z2-7]{32})$')
_PAGE_SIZE = 100


def _api_get(path, params=None):
    """JSON from the API, or None on any failure."""
    response = client.get(f'{Sources._BASE_URL}{path}', params=params, timeout=20)
    if not response or response.status_code != 200:
        return None
    try:
        return response.json()
    except Exception as e:
        control.log(f'TsukiHime: bad JSON from {path}: {e}', 'error')
        return None


def _lookup_anime(mal_id, anilist_id=None, anidb_id=None):
    """TsukiHime anime id for a show. Failures return None so they are not cached."""
    for route, value in (('mal', mal_id), ('anilist', anilist_id), ('anidb', anidb_id)):
        if not value:
            continue
        data = _api_get(f'/v1/animes/{route}/{int(value)}')
        if data and data.get('id'):
            return {'id': int(data['id']), 'is_movie': int(data.get('is_movie') or 0)}
    return None


def _normalize_hash(value):
    """Lowercase hex infohash, converting base32, or '' when it isn't one."""
    value = (value or '').strip()
    if not _HASH_RE.match(value):
        return ''
    if len(value) == 32:
        import base64
        try:
            return base64.b32decode(value.upper()).hex()
        except Exception:
            return ''
    return value.lower()


class Sources(BrowserBase):
    _BASE_URL = 'https://api.tsukihime.org'

    def __init__(self):
        self.cached = []
        self.uncached = []
        self.sources = []
        self.filter_kwargs = {}
        self.season_episode = None
        self.absolute_episode = None

    def _resolve_anime(self, mal_id):
        mapping = database.get_mappings(mal_id, 'mal_id') or {}
        anilist_id = mapping.get('anilist_id')
        anidb_id = mapping.get('anidb_id')
        return database.get(_lookup_anime, 24, mal_id, anilist_id, anidb_id, key='tsukihime')

    @staticmethod
    def _format_size(filesize_bytes):
        try:
            size = float(filesize_bytes)
        except (ValueError, TypeError):
            return '0 B'
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if size < 1024:
                return f'{size:.2f} {unit}'
            size /= 1024
        return f'{size:.2f} PB'

    @staticmethod
    def _build_magnet(info_hash, name):
        from urllib.parse import quote
        trackers = ''.join(f'&tr={quote(t, safe="")}' for t in _TRACKERS)
        return f'magnet:?xt=urn:btih:{info_hash}&dn={quote(name or "", safe="")}{trackers}'

    def _fetch_episode(self, anime_id, episode):
        """Releases TsukiHime has matched to one episode number (up to two pages)."""
        results = []
        for offset in (0, _PAGE_SIZE):
            data = _api_get(f'/v1/animes/{anime_id}/episodes/{int(episode)}', {'limit': _PAGE_SIZE, 'offset': offset})
            if not data:
                break
            results += data.get('results') or []
            if int(data.get('total') or 0) <= offset + _PAGE_SIZE:
                break
        return results

    def _fetch_batches(self, anime_id):
        """The largest releases for the show, which is where season and series packs are."""
        data = _api_get('/v1/torrents', {'anime_id': anime_id, 'limit': _PAGE_SIZE, 'sort_by': 'totalsize', 'order': 'desc'})
        results = (data or {}).get('results') or []
        return [r for r in results if r.get('episode_no') is None and int(r.get('filecount') or 0) != 1]

    def _results_to_list(self, results):
        """Convert API releases to the standard torrent list format, one entry per hash."""
        list_ = []
        seen = set()
        for item in results:
            try:
                info_hash = _normalize_hash(item.get('btih'))
                if not info_hash or info_hash in seen:
                    continue
                seen.add(info_hash)
                name = item.get('name') or ''
                size = int(item.get('totalsize') or 0)
                list_.append({
                    'name': name,
                    'magnet': self._build_magnet(info_hash, name),
                    'hash': info_hash,
                    'size': self._format_size(size),
                    'byte_size': size,
                    'seeders': 0,
                    'leechers': 0,
                    'downloads': 0,
                    'date': int(item.get('source_date') or 0),
                })
            except Exception as e:
                control.log(f'TsukiHime: failed to parse result: {e}', 'error')
        return list_

    def get_sources(self, query, mal_id, episode, status, media_type, season=None, part=None, hints=None):
        empty = {'cached': [], 'uncached': []}
        try:
            hints = hints or {}
            self.filter_kwargs = source_utils.filter_kwargs(hints)
            self.season_episode = hints.get('season_episode')
            self.absolute_episode = hints.get('absolute_episode')

            anime = self._resolve_anime(mal_id)
            if not anime:
                control.log(f'TsukiHime: no anime found for mal_id={mal_id}')
                return empty

            if media_type == 'movie':
                self.sources = self.get_movie_sources(anime['id'], mal_id)
            else:
                self.sources = self.get_episode_sources(anime['id'], mal_id, episode, season, part)
            self.append_cache_uncached_noduplicates()
            control.log(f'TsukiHime: {len(self.cached)} cached, {len(self.uncached)} uncached returned')
            return {'cached': self.cached, 'uncached': self.uncached}
        except Exception as e:
            control.log(f'TsukiHime: scrape failed: {e}', 'error')
            return empty

    def _debrid_split(self, filtered, mal_id, episode, media_type):
        cache_list, uncached_list = Debrid().torrentCacheCheck(filtered, mal_id=mal_id, episode=episode, media_type=media_type)
        cache_list = sorted(cache_list, key=lambda k: k.get('date', 0), reverse=True)
        uncached_list = sorted(uncached_list, key=lambda k: k.get('date', 0), reverse=True)
        control.log(f'TsukiHime: {len(filtered)} torrents -> {len(cache_list)} cached, {len(uncached_list)} uncached')
        results = []
        if cache_list:
            results += utils.parallel_process(cache_list, partial(self.parse_tsukihime_view, episode=episode))
        if control.getBool('show.uncached') and uncached_list:
            results += utils.parallel_process(uncached_list, partial(self.parse_tsukihime_view, episode=episode, cached=False))
        return results

    def get_episode_sources(self, anime_id, mal_id, episode, season, part):
        season_zfill = str(season).zfill(2) if season else '01'
        episode_zfill = str(episode).zfill(2)

        # A split cour or a continuous numbering can number the same episode differently
        numbers = []
        for number in (episode, self.season_episode, self.absolute_episode):
            try:
                number = int(number)
            except (ValueError, TypeError):
                continue
            if number > 0 and number not in numbers:
                numbers.append(number)

        tasks = [('episode', n) for n in numbers] + [('batch', None)]

        def run(task):
            kind, number = task
            try:
                if kind == 'batch':
                    return self._fetch_batches(anime_id)
                return self._fetch_episode(anime_id, number)
            except Exception as e:
                control.log(f'TsukiHime: {kind} request failed: {e}', 'error')
                return []

        raw = []
        for results in utils.parallel_process(tasks, run):
            raw += results

        list_ = self._results_to_list(raw)
        filtered = source_utils.filter_sources('tsukihime', list_, mal_id, int(season_zfill), int(episode_zfill), part, **self.filter_kwargs)
        control.log(f'TsukiHime: {len(raw)} raw, {len(list_)} unique, {len(filtered)} after filter')
        if not filtered:
            return []
        return self._debrid_split(filtered, mal_id, episode_zfill, 'episode')

    def get_movie_sources(self, anime_id, mal_id):
        data = _api_get('/v1/torrents', {'anime_id': anime_id, 'limit': _PAGE_SIZE})
        raw = (data or {}).get('results') or []
        list_ = self._results_to_list(raw)
        filtered = source_utils.filter_sources('tsukihime', list_, mal_id)
        control.log(f'TsukiHime: movie {len(raw)} raw, {len(list_)} unique, {len(filtered)} after filter')
        if not filtered:
            return []
        return self._debrid_split(filtered, mal_id, '1', 'movie')

    @staticmethod
    def parse_tsukihime_view(res, episode, cached=True):
        source = {
            'release_title': res['name'],
            'hash': res['hash'],
            'type': 'torrent',
            'quality': source_utils.getQuality(res['name']),
            'debrid_provider': res.get('debrid_provider'),
            'provider': 'tsukihime',
            'episode_re': episode,
            'size': res['size'],
            'byte_size': res.get('byte_size', 0),
            'info': source_utils.get_release_info(res),
            'lang': source_utils.getAudio_lang(res['name']),
            'channel': source_utils.getAudio_channel(res['name']),
            'sub': source_utils.getSubtitle_lang(res['name']),
            'cached': cached,
            'seeders': res['seeders'],
        }

        if not cached:
            source['magnet'] = res['magnet']
            source['type'] += ' (uncached)'

        return source

    def append_cache_uncached_noduplicates(self):
        unique = {}
        for source in self.sources:
            key = (source.get('hash'), source.get('debrid_provider'))
            if not key[0]:
                continue
            current = unique.get(key)
            if current is None or source.get('byte_size', 0) > current.get('byte_size', 0):
                unique[key] = source

        self.cached = []
        self.uncached = []
        for source in unique.values():
            if source['cached']:
                self.cached.append(source)
            else:
                self.uncached.append(source)
