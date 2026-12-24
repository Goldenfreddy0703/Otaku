"""SeaDex (releases.moe): the community's curated best release(s) per AniList entry.

One PocketBase request returns every recommended torrent for an AniList ID, with its file list.
Releases are mostly full batches, so the debrid cache check picks the episode file out of them.
Private tracker entries have no public info hash and are skipped.
"""
import re
import base64

from functools import partial
from urllib.parse import quote
from resources.lib.debrid import Debrid
from resources.lib.ui import database, source_utils, control, client, utils
from resources.lib.ui.BrowserBase import BrowserBase


class Sources(BrowserBase):
    _BASE_URL = 'https://seadex.moe/api/collections/entries/records'
    _ANILIST_URL = 'https://graphql.anilist.co'
    _TRACKERS = (
        'http://nyaa.tracker.wf:7777/announce',
        'udp://open.stat.eu:6969/announce',
        'udp://tracker.opentrackr.org:1337/announce',
        'udp://exodus.desync.com:6969/announce',
    )
    _VIDEO_FILE = re.compile(r'\.(?:mkv|mp4|avi|m2ts|ts|webm|mov|wmv)$', re.IGNORECASE)
    _EPISODE_TOKEN = re.compile(r'\s*(?:\bS\d{1,2}E\d{1,4}(?:v\d)?\b|-\s?\d{1,4}(?:v\d)?(?=[\s\[(._]|$))', re.IGNORECASE)

    def __init__(self):
        self.sources = []
        self.cached = []
        self.uncached = []

    # ── IDs and API ──────────────────────────────────────────────────────

    @staticmethod
    def _anilist_by_mal(mal_id):
        """AniList ID for a MAL ID through AniList's own GraphQL, or None when the lookup fails."""
        query = 'query ($idMal: Int) { Media(idMal: $idMal, type: ANIME) { id } }'
        response = client.post(Sources._ANILIST_URL, json_data={'query': query, 'variables': {'idMal': int(mal_id)}}, timeout=15)
        if not response or response.status_code != 200:
            return None
        try:
            return int(response.json()['data']['Media']['id'])
        except Exception:
            return None

    def _get_anilist_id(self, mal_id):
        mapping = database.get_mappings(mal_id, 'mal_id') or {}
        anilist_id = mapping.get('anilist_id')
        if anilist_id:
            return int(anilist_id)
        # Shows newer than the mappings database
        anilist_id = database.get(self._anilist_by_mal, 24, mal_id)
        if anilist_id:
            try:
                database.add_mapping_id(mal_id, 'anilist_id', anilist_id)
            except Exception as e:
                control.log(f'SeaDex: Could not store AniList ID {anilist_id}: {e}', 'error')
        return anilist_id

    @staticmethod
    def _fetch_torrents(anilist_id):
        """Recommended torrents for an AniList ID. [] when SeaDex has no entry; None when the request fails (so it isn't cached)."""
        response = client.get(Sources._BASE_URL, params={'filter': f'alID={int(anilist_id)}', 'expand': 'trs'}, timeout=20)
        if not response or response.status_code != 200:
            return None
        try:
            items = response.json().get('items') or []
        except Exception as e:
            control.log(f'SeaDex: Failed to parse response: {e}', 'error')
            return None
        torrents = []
        for item in items:
            for tr in (item.get('expand') or {}).get('trs') or []:
                info_hash = Sources._info_hash(tr.get('infoHash'))
                if not info_hash:
                    continue
                torrents.append({
                    'hash': info_hash,
                    'group': tr.get('releaseGroup') or '',
                    'tracker': tr.get('tracker') or '',
                    'best': bool(tr.get('isBest')),
                    'dual': bool(tr.get('dualAudio')),
                    'tags': [str(t) for t in tr.get('tags') or []],
                    'notes': item.get('notes') or '',
                    'files': [(f.get('name') or '', int(f.get('length') or 0)) for f in tr.get('files') or []],
                })
        return torrents

    @staticmethod
    def _info_hash(value):
        """Lowercase hex info hash from a 40-hex or 32-base32 string, else None (private trackers send '<redacted>')."""
        value = (value or '').strip()
        if re.fullmatch(r'[0-9a-fA-F]{40}', value):
            return value.lower()
        if re.fullmatch(r'[A-Za-z2-7]{32}', value):
            try:
                return base64.b16encode(base64.b32decode(value.upper())).decode().lower()
            except Exception:
                return None
        return None

    # ── Releases ─────────────────────────────────────────────────────────

    @staticmethod
    def _format_size(filesize_bytes):
        try:
            size = int(filesize_bytes)
        except (ValueError, TypeError):
            return '0 B'
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if size < 1024:
                return f'{size:.2f} {unit}'
            size /= 1024
        return f'{size:.2f} PB'

    @classmethod
    def _video_files(cls, torrent):
        return [(name, length) for name, length in torrent['files'] if cls._VIDEO_FILE.search(name)]

    @classmethod
    def _release_name(cls, torrent):
        """A release title from the first video file, minus its episode number, so quality and audio tags still parse."""
        videos = cls._video_files(torrent)
        stem = cls._VIDEO_FILE.sub('', videos[0][0] if videos else (torrent['files'][0][0] if torrent['files'] else ''))
        name = cls._EPISODE_TOKEN.sub('', stem.rsplit('/', 1)[-1]).strip()
        name = re.sub(r'\s{2,}', ' ', name)
        group = torrent['group']
        if group and group.lower() not in name.lower():
            name = f'[{group}] {name}'
        if torrent['dual'] and 'dual audio' not in name.lower():
            name += ' [Dual Audio]'
        if len(videos) > 1:
            name += ' [Batch]'
        return name or f'[{group}] SeaDex release'

    @classmethod
    def _has_episode(cls, torrent, episodes):
        """True when a video file in the release carries one of the episode numbers (or it is a lone file for episode 1)."""
        videos = cls._video_files(torrent)
        if len(videos) == 1 and 1 in episodes:
            return True
        patterns = [source_utils.get_cache_check_reg(ep) for ep in episodes]
        for name, _ in videos:
            path = re.sub(r'\[.*?]', '', name.rsplit('/', 1)[-1])
            if any(p.search(path) for p in patterns):
                return True
        return False

    @classmethod
    def _movie_file(cls, torrent):
        """The movie's file name: the largest video in the release (extras are smaller)."""
        videos = cls._video_files(torrent)
        return max(videos, key=lambda f: f[1])[0].rsplit('/', 1)[-1] if videos else ''

    def _to_list(self, torrents, is_movie=False):
        list_ = []
        for tr in torrents:
            byte_size = sum(length for _, length in tr['files'])
            name = self._release_name(tr)
            list_.append({
                # A movie's file has no episode number to find it by, so the debrid is told its name
                'filename': self._movie_file(tr) if is_movie else '',
                'name': name,
                'magnet': f"magnet:?xt=urn:btih:{tr['hash']}&dn={quote(name)}" + ''.join(f'&tr={quote(t, safe="")}' for t in self._TRACKERS),
                'hash': tr['hash'],
                'size': self._format_size(byte_size),
                'byte_size': byte_size,
                'seeders': 0,
                'leechers': 0,
                'downloads': 0,
                'best': tr['best'],
                # Shown in the SeaDex release list; .get(): torrents cached before these were stored lack them
                'seadex': {'group': tr['group'], 'best': tr['best'], 'dual': tr['dual'],
                           'tags': tr.get('tags', []), 'notes': tr.get('notes', '')},
            })
        return list_

    # ── Scrape ───────────────────────────────────────────────────────────

    def get_sources(self, query, mal_id, episode, status, media_type, season=None, part=None, hints=None):
        try:
            return self._get_sources(mal_id, episode, media_type, season, part, hints or {})
        except Exception as e:
            control.log(f'SeaDex: Scrape failed: {e}', 'error')
            return {'cached': [], 'uncached': []}

    def _get_sources(self, mal_id, episode, media_type, season, part, hints):
        empty = {'cached': [], 'uncached': []}
        anilist_id = self._get_anilist_id(mal_id)
        if not anilist_id:
            control.log(f'SeaDex: No AniList ID for MAL {mal_id}')
            return empty
        # The key names the format: answers cached before the notes and tags were stored are not reused
        torrents = database.get(self._fetch_torrents, 24, anilist_id, key='notes')
        if not torrents:
            control.log(f'SeaDex: 0 torrents for AniList {anilist_id}')
            return empty

        is_movie = media_type == 'movie'
        episode_zfill = '1' if is_movie else str(episode).zfill(2)
        if not is_movie:
            episodes = {int(episode)}
            for key in ('season_episode', 'absolute_episode'):
                if str(hints.get(key) or '').isdigit():
                    episodes.add(int(hints[key]))
            torrents = [t for t in torrents if self._has_episode(t, episodes)]
            if not torrents:
                control.log(f'SeaDex: 0 torrents contain episode {episode} for AniList {anilist_id}')
                return empty

        # Release names carry no episode number, so the title filter would reject batches; the file check above is the filter
        list_ = {i['hash']: i for i in self._to_list(torrents, is_movie)}.values()
        cache_list, uncached_list = Debrid().torrentCacheCheck(
            list(list_), mal_id=mal_id, episode=episode_zfill, media_type='movie' if is_movie else 'episode')
        cache_list = sorted(cache_list, key=lambda k: not k.get('best'))
        uncached_list = sorted(uncached_list, key=lambda k: not k.get('best'))
        control.log(f'SeaDex: {len(list_)} torrents -> {len(cache_list)} cached, {len(uncached_list)} uncached')

        mapfunc = partial(self.parse_seadex_view, episode=episode_zfill)
        self.sources = utils.parallel_process(cache_list, mapfunc) if cache_list else []
        if control.getBool('show.uncached') and uncached_list:
            self.sources += utils.parallel_process(uncached_list, partial(self.parse_seadex_view, episode=episode_zfill, cached=False))
        self.append_cache_uncached_noduplicates()
        return {'cached': self.cached, 'uncached': self.uncached}

    @staticmethod
    def parse_seadex_view(res, episode, cached=True):
        info = source_utils.get_release_info(res)
        info.append('SEADEX')
        if res.get('best'):
            info.append('BEST')
        source = {
            'release_title': res['name'],
            'hash': res['hash'],
            'type': 'torrent',
            'quality': source_utils.getQuality(res['name']),
            'debrid_provider': res.get('debrid_provider'),
            'provider': 'seadex',
            'episode_re': episode,
            'size': res['size'],
            'byte_size': res.get('byte_size', 0),
            'info': info,
            'lang': source_utils.getAudio_lang(res['name']),
            'channel': source_utils.getAudio_channel(res['name']),
            'sub': source_utils.getSubtitle_lang(res['name']),
            'cached': cached,
            'seeders': res['seeders'],
            'seadex': res.get('seadex') or {},
        }
        if res.get('filename'):
            source['filename'] = res['filename']

        if not cached:
            source['magnet'] = res['magnet']
            source['type'] += ' (uncached)'

        return source

    def append_cache_uncached_noduplicates(self):
        unique = {}
        for source in self.sources:
            key = (source.get('hash'), source.get('debrid_provider'))
            if key[0] and key not in unique:
                unique[key] = source

        self.cached = []
        self.uncached = []
        for source in unique.values():
            if source['cached']:
                self.cached.append(source)
            else:
                self.uncached.append(source)
