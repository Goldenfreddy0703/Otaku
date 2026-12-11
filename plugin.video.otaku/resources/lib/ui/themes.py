"""Anime opening/ending videos from AnimeThemes for the trailers list.

AnimeThemes' GraphQL API lists every OP/ED of a series by MyAnimeList id, with a
direct .webm link. The video host's anti-bot protection rejects Kodi's own HTTP
client, so a selected theme is downloaded with Python into a small cache and the
local file is played.
"""
import os
import time
import urllib.request
from urllib.parse import urlencode

import xbmcgui
import xbmcplugin
import xbmcvfs

from resources.lib.ui import client, control, database

_GRAPHQL = 'https://graphql.animethemes.moe/'
_VIDEO_HOST = 'https://v.animethemes.moe/'
_USER_AGENT = 'Mozilla/5.0 (compatible; Otaku-Kodi)'
_TIMEOUT = 6
_CACHE_HOURS = 24 * 7
_CACHE_DIR = 'special://temp/otaku_themes/'
_KEEP_FILES = 6
_CHUNK = 256 * 1024
_TYPE_NAMES = {'OP': 'Opening', 'ED': 'Ending'}
_QUERY = '''{ findAnimeByExternalSite(site: MAL, id: [%d]) {
  images { nodes { facet link } }
  animethemes { type sequence slug
    song { title { romaji } performances { artist { name { main } } } }
    animethemeentries { version nsfw videos { nodes { link resolution nc } } } } } }'''


def _pick_video(nodes):
    """Prefer a creditless video when it is at least 720p, otherwise the highest resolution."""
    def rank(video):
        resolution = video.get('resolution') or 0
        return (bool(video.get('nc')) and resolution >= 720, resolution, bool(video.get('nc')))
    usable = [v for v in nodes or [] if str(v.get('link') or '').startswith(_VIDEO_HOST)]
    return max(usable, key=rank) if usable else None


def _parse(anime_list):
    themes = []
    cover = ''
    for anime in anime_list or []:
        images = (anime.get('images') or {}).get('nodes') or []
        cover = cover or next((i['link'] for i in images if i.get('facet') == 'LARGE_COVER' and i.get('link')), '')
        for theme in anime.get('animethemes') or []:
            kind = theme.get('type')
            if kind not in _TYPE_NAMES or '-' in (theme.get('slug') or ''):
                continue  # '-' marks dub/regional variants such as OP1-EN
            entries = [e for e in theme.get('animethemeentries') or [] if not e.get('nsfw')]
            entries.sort(key=lambda e: e.get('version') or 1)
            video = next((v for v in (_pick_video((e.get('videos') or {}).get('nodes')) for e in entries) if v), None)
            if not video:
                continue
            song = theme.get('song') or {}
            title = (song.get('title') or {}).get('romaji') or ''
            artists = ', '.join(((p.get('artist') or {}).get('name') or {}).get('main') or ''
                                for p in song.get('performances') or [] if p.get('artist'))
            themes.append({
                'slug': theme.get('slug') or kind, 'type': kind, 'sequence': theme.get('sequence') or 0,
                'title': title, 'artists': artists, 'url': video['link'],
            })
    themes.sort(key=lambda t: (0 if t['type'] == 'OP' else 1, t['sequence']))
    return themes, cover


def _fetch(mal_id):
    try:
        r = client.post(_GRAPHQL, json_data={'query': _QUERY % int(mal_id)},
                        headers={'User-Agent': _USER_AGENT, 'Accept': 'application/json'}, timeout=_TIMEOUT)
        data = (r.json() if r else None) or {}
    except Exception as e:
        control.log(f'Themes: AnimeThemes request failed for {mal_id}: {e}', level='warning')
        return None
    if 'data' not in data:
        return None  # unreachable or error: do not cache
    themes, cover = _parse((data['data'] or {}).get('findAnimeByExternalSite'))
    return {'themes': themes, 'cover': cover}


def fetch_themes(mal_id):
    """Return ({'slug','type','sequence','title','artists','url'} list, cover url), cached for 7 days."""
    try:
        cached = database.get(_fetch, _CACHE_HOURS, str(mal_id)) or {}
    except Exception as e:
        control.log(f'Themes: fetch failed for {mal_id}: {e}', level='warning')
        cached = {}
    # Filter again on read so results cached before a filter change are cleaned up too.
    return [t for t in cached.get('themes') or [] if '-' not in t.get('slug', '')], cached.get('cover') or ''


def label(theme):
    text = theme['slug']
    if theme['title']:
        text += f" · {theme['title']}"
    if theme['artists']:
        text += f" — {theme['artists']}"
    return text


def play_url(mal_id, theme):
    query = urlencode({'url': theme['url'], 'name': label(theme)})
    return f'plugin://{control.ADDON_ID}/theme_play/{mal_id}?{query}'


def list_items(mal_id):
    """(url, ListItem) pairs for the video list, OPs first then EDs."""
    themes, cover = fetch_themes(mal_id)
    items = []
    for theme in themes:
        url = play_url(mal_id, theme)
        # No label2: some skins render it as an actor role ("as ...").
        liz = xbmcgui.ListItem(label=label(theme), path=url)
        liz.setProperty('IsPlayable', 'true')
        if cover:
            liz.setArt({'thumb': cover, 'icon': cover, 'poster': cover})
        items.append((url, liz))
    return items


def _local_path(url):
    folder = xbmcvfs.translatePath(_CACHE_DIR)
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, os.path.basename(url.split('?', 1)[0]))


def _prune(folder, keep):
    files = [os.path.join(folder, f) for f in os.listdir(folder) if f.endswith('.webm')]
    files.sort(key=os.path.getmtime, reverse=True)
    for stale in files[keep:]:
        try:
            os.remove(stale)
        except OSError:
            pass


def _download(url, target, name):
    """Download url to target with a cancellable progress dialog. Returns True when complete."""
    partial = target + '.part'
    dialog = xbmcgui.DialogProgress()
    dialog.create(control.ADDON_NAME, f'Loading {name}')
    try:
        request = urllib.request.Request(url, headers={'User-Agent': _USER_AGENT})
        with urllib.request.urlopen(request, timeout=15) as response, open(partial, 'wb') as out:
            total = int(response.headers.get('Content-Length') or 0)
            done = 0
            while True:
                if dialog.iscanceled():
                    return False
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if total:
                    dialog.update(int(done * 100 / total), f'Loading {name}')
        if total and done < total:
            return False
        os.replace(partial, target)
        return True
    except Exception as e:
        control.log(f'Themes: download failed {url}: {e}', level='warning')
        return False
    finally:
        dialog.close()
        if os.path.exists(partial):
            try:
                os.remove(partial)
            except OSError:
                pass


def play(params):
    handle = control.HANDLE
    url = params.get('url') or ''
    name = params.get('name') or 'theme'
    if not url.startswith(_VIDEO_HOST):
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
        return
    target = _local_path(url)
    if os.path.exists(target):
        os.utime(target, (time.time(), time.time()))  # keep recently played themes in the cache
    elif not _download(url, target, name):
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())
        control.notify(control.ADDON_NAME, 'Could not load this theme', time=3000)
        return
    _prune(os.path.dirname(target), _KEEP_FILES)
    liz = xbmcgui.ListItem(label=name, path=target)
    liz.getVideoInfoTag().setTitle(name)
    xbmcplugin.setResolvedUrl(handle, True, liz)
