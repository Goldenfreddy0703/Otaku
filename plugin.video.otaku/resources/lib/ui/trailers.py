"""Keyless YouTube trailer lookup for the Trailers and Themes context menu entry and skins.

Videos come from AniList, the MAL API (control.MAL_API_BASE_URL) and Kitsu; playback is handed to plugin.video.youtube
by video id, which needs no API key. The YouTube list also shows the series'
openings and endings (see themes.py).
"""
from concurrent.futures import ThreadPoolExecutor

import xbmcgui
import xbmcplugin

from resources.lib.ui import client, control, database, themes

_ANILIST = 'https://graphql.anilist.co'
_KITSU = 'https://kitsu.io/api/edge/anime/'
_TIMEOUT = 3  # seconds per connect/read; a slow or down source must not stall the info page
_CACHE_HOURS = 24 * 7
_MAX_ITEMS = 25
_MAX_THEMES = 80  # long runners like One Piece have 70+ openings and endings
_YT_PLAY = 'plugin://plugin.video.youtube/play/?video_id='
_THUMB = 'https://i.ytimg.com/vi/{}/hqdefault.jpg'
_ANILIST_QUERY = 'query ($id: Int) { Media(idMal: $id, type: ANIME) { trailer { id site } } }'


def _mal_get(path):
    """GET a MAL API endpoint; on HTTP 429 wait one second and retry once."""
    for attempt in range(2):
        try:
            r = client.get(f'{control.MAL_API_BASE_URL}{path}', timeout=_TIMEOUT)
        except Exception as e:
            control.log(f'Trailers: MAL API request failed {path}: {e}', level='warning')
            return None
        if r:
            try:
                return r.json()
            except Exception:
                return None
        if getattr(r, 'status_code', None) == 429 and attempt == 0:
            control.sleep(1000)
            continue
        return None
    return None


# Each source returns a list of videos, or None when the source could not be reached.

def _mal_main(mal_id):
    res = _mal_get(f'/anime/{mal_id}')
    if res is None:
        return None
    yt = (res.get('data') or {}).get('trailer') or {}
    if yt.get('youtube_id'):
        return [{'id': yt['youtube_id'], 'name': 'Trailer', 'type': 'Trailer'}]
    return []


def _anilist_trailer(mal_id):
    try:
        r = client.post(_ANILIST, json_data={'query': _ANILIST_QUERY, 'variables': {'id': int(mal_id)}}, timeout=_TIMEOUT)
        if not r:
            return None
        media = ((r.json() or {}).get('data') or {}).get('Media') or {}
    except Exception as e:
        control.log(f'Trailers: AniList request failed: {e}', level='warning')
        return None
    trailer = media.get('trailer') or {}
    if trailer.get('id') and str(trailer.get('site', '')).lower() == 'youtube':
        return [{'id': trailer['id'], 'name': 'Trailer', 'type': 'Trailer'}]
    return []


def _mal_promos(mal_id):
    res = _mal_get(f'/anime/{mal_id}/videos')
    if res is None:
        return None
    items = []
    for promo in (res.get('data') or {}).get('promo') or []:
        yt_id = (promo.get('trailer') or {}).get('youtube_id')
        if not yt_id:
            continue
        title = promo.get('title') or 'Promo'
        lowered = title.lower()
        is_trailer = 'trailer' in lowered or 'pv' in lowered
        items.append({'id': yt_id, 'name': title, 'type': 'Trailer' if is_trailer else 'Promo'})
    return items


def _kitsu_trailer(mal_id):
    kitsu_id = (database.get_unique_ids(mal_id, 'mal_id') or {}).get('kitsu_id')
    if not kitsu_id or str(kitsu_id) == 'None':
        return []
    try:
        r = client.get(f'{_KITSU}{kitsu_id}', timeout=_TIMEOUT)
        if not r:
            return None
        attributes = ((r.json() or {}).get('data') or {}).get('attributes') or {}
    except Exception as e:
        control.log(f'Trailers: Kitsu request failed: {e}', level='warning')
        return None
    yt_id = attributes.get('youtubeVideoId')
    return [{'id': yt_id, 'name': 'Trailer', 'type': 'Trailer'}] if yt_id else []


# Best source first; all run in parallel so one slow source costs at most _TIMEOUT.
_SOURCES = (_anilist_trailer, _mal_main, _kitsu_trailer, _mal_promos)


def _run_source(source, mal_id):
    try:
        return source(mal_id)
    except Exception as e:
        control.log(f'Trailers: {source.__name__} failed: {e}', level='warning')
        return None


def _fetch_all(mal_id):
    merged = []
    seen = set()
    with ThreadPoolExecutor(max_workers=len(_SOURCES)) as pool:
        results = list(pool.map(lambda source: _run_source(source, mal_id), _SOURCES))
    for found in results:
        for item in found or []:
            if item['id'] not in seen:
                seen.add(item['id'])
                merged.append(item)
    # Cache what we found, or a confirmed "no trailers" when every source answered.
    # When a source was unreachable and nothing was found, return None so it is retried.
    if merged or all(found is not None for found in results):
        return {'videos': merged}
    return None


def fetch_videos(mal_id):
    """Return [{'id', 'name', 'type'}], best first, cached for 7 days per mal_id."""
    try:
        cached = database.get(_fetch_all, _CACHE_HOURS, str(mal_id))
        return (cached or {}).get('videos') or []
    except Exception as e:
        control.log(f'Trailers: fetch failed for {mal_id}: {e}', level='warning')
        return []


def play(mal_id):
    handle = control.HANDLE
    videos = fetch_videos(mal_id)
    if not videos:
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
        control.notify(control.ADDON_NAME, 'No trailer found', time=3000)
        return
    xbmcplugin.setResolvedUrl(handle, True, xbmcgui.ListItem(path=_YT_PLAY + videos[0]['id']))


def list_videos(mal_id):
    handle = control.HANDLE
    videos = fetch_videos(mal_id)[:_MAX_ITEMS]
    themes_items = themes.list_items(mal_id)[:_MAX_THEMES]
    if not videos and not themes_items:
        # An empty folder rather than a failed one: opened from a widget, a failed folder
        # leaves the Videos window on its root instead of returning
        control.notify(control.ADDON_NAME, 'No trailers or themes found', time=3000)
    for video in videos:
        thumb = _THUMB.format(video['id'])
        liz = xbmcgui.ListItem(label=video['name'], path=_YT_PLAY + video['id'])
        liz.setProperty('IsPlayable', 'true')
        liz.setArt({'thumb': thumb, 'icon': thumb, 'poster': thumb})
        xbmcplugin.addDirectoryItem(handle, _YT_PLAY + video['id'], liz, False)
    for url, liz in themes_items:
        xbmcplugin.addDirectoryItem(handle, url, liz, False)
    xbmcplugin.setContent(handle, 'videos')
    xbmcplugin.endOfDirectory(handle)
