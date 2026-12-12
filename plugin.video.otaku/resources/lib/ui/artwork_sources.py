"""artwork_sources.py - Artwork candidates from every source
============================================================
Newer seasons often have no TVDB/TMDb mapping, so Fanart.tv, TMDb and TVDB return
nothing and the list falls back to the (low resolution) cover. This module:

- finds the series IDs of an earlier season by following MAL's prequel chain,
  so backgrounds come from the whole series (the way TMDb-based add-ons show them);
- lists every background and poster available for a show, with its source and
  size, for the Select Fanart / Select Poster pickers;
- stores and reads per-show poster selections.
"""

import random

from resources.lib.endpoints import fanart, tmdb, tvdb
from resources.lib.ui import client, control, database, utils

ANILIST_URL = 'https://graphql.anilist.co'
KITSU_URL = 'https://kitsu.io/api/edge/anime/'
MAX_PREQUEL_HOPS = 8
# Keeps the pickers short enough to scroll with a remote.
MAX_PER_SOURCE = 20
_IMAGES_QUERY = '''
query ($id: Int) {
  Media(idMal: $id, type: ANIME) { bannerImage coverImage { extraLarge } }
}'''


# ═══════════════════════════════════════════════════════════════════════════
#  Series IDs from the prequel chain
# ═══════════════════════════════════════════════════════════════════════════

def _usable_ids(meta_ids):
    """TVDB/TMDb IDs from a mapping row, ignoring placeholders such as 'movie'."""
    ids = {}
    for key in ('thetvdb_id', 'themoviedb_id'):
        value = (meta_ids or {}).get(key)
        if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
            ids[key] = int(value)
    return ids


def find_series_ids(mal_id):
    """Return TVDB/TMDb IDs of the nearest earlier season that has them, or {}."""
    seen = {mal_id}
    current = mal_id
    for _ in range(MAX_PREQUEL_HOPS):
        prequels = [p for p in control.safe_call(utils.get_prequels, current, default=[], log_msg='MAL prequel lookup failed') or []
                    if p not in seen]
        if not prequels:
            break
        for prequel_id in prequels:
            seen.add(prequel_id)
            ids = _usable_ids(database.get_mappings(prequel_id, 'mal_id'))
            if ids:
                control.log(f'Artwork: using series IDs {ids} from prequel mal_id={prequel_id} for mal_id={mal_id}')
                return ids
        current = prequels[0]
    return {}


# ═══════════════════════════════════════════════════════════════════════════
#  Kitsu and AniList images
# ═══════════════════════════════════════════════════════════════════════════

def kitsu_images(mal_id):
    """Kitsu's wide cover (3360x800 when available) and poster for a show."""
    kitsu_id = (database.get_mappings(mal_id, 'mal_id') or {}).get('kitsu_id')
    if not kitsu_id:
        return {}
    response = client.get(f'{KITSU_URL}{kitsu_id}', headers={'Accept': 'application/vnd.api+json'})
    attributes = ((control.safe_json(response) or {}).get('data') or {}).get('attributes') or {}
    images = {}
    cover = attributes.get('coverImage') or {}
    if cover.get('original'):
        size = ((cover.get('meta') or {}).get('dimensions') or {}).get('large') or {}
        images['cover'] = (cover['original'], size.get('width'), size.get('height'))
    poster = attributes.get('posterImage') or {}
    if poster.get('original'):
        images['poster'] = poster['original']
    return images


def anilist_images(mal_id):
    response = client.post(ANILIST_URL, json_data={'query': _IMAGES_QUERY, 'variables': {'id': int(mal_id)}})
    media = ((control.safe_json(response) or {}).get('data') or {}).get('Media') or {}
    return {'banner': media.get('bannerImage'), 'poster': (media.get('coverImage') or {}).get('extraLarge')}


# ═══════════════════════════════════════════════════════════════════════════
#  Picker candidates
# ═══════════════════════════════════════════════════════════════════════════

def _provider_art(meta_ids, mtype):
    """Unlimited artwork from Fanart.tv, TMDb and TVDB for a set of IDs."""
    if not meta_ids:
        return []
    results = []
    for name, getter in (('Fanart.tv', fanart.getArt), ('TMDb', tmdb.getArt), ('TVDB', tvdb.getArt)):
        art = control.safe_call(getter, meta_ids, mtype, limit=None, default={}, log_msg=f'{name} fetch failed') or {}
        results.append((name, art))
    return results


_HOST_LABELS = (('fanart.tv', 'Fanart.tv'), ('tmdb.org', 'TMDb'), ('thetvdb.com', 'TVDB'), ('kitsu', 'Kitsu'),
                ('anilist.co', 'AniList'), ('myanimelist.net', 'MyAnimeList'))


def _source_label(url):
    return next((label for host, label in _HOST_LABELS if host in url), 'Other')


def _add(choices, url, label):
    if url and url not in {c['url'] for c in choices}:
        choices.append({'url': url, 'label': label})


def _add_many(choices, urls, label):
    for url in (urls or [])[:MAX_PER_SOURCE]:
        _add(choices, url, label)


def _show_ids(mal_id):
    own = _usable_ids(database.get_mappings(mal_id, 'mal_id'))
    return own, ({} if own else find_series_ids(mal_id))


def background_choices(mal_id, mtype='tv', stored=None):
    """Every background for a show: full-size art first, the cover last."""
    choices = []
    for url in stored or []:
        _add(choices, url, f'{_source_label(url)} (in use)')
    own, series = _show_ids(mal_id)
    for ids, scope in ((own, ''), (series, ' (series)')):
        for name, art in _provider_art(ids, mtype):
            _add_many(choices, art.get('fanart'), f'{name}{scope}')
    kitsu = control.safe_call(kitsu_images, mal_id, default={}, log_msg='Kitsu image fetch failed') or {}
    if kitsu.get('cover'):
        url, width, height = kitsu['cover']
        _add(choices, url, f'Kitsu banner {width}x{height}' if width else 'Kitsu banner')
    anilist = control.safe_call(anilist_images, mal_id, default={}, log_msg='AniList image fetch failed') or {}
    _add(choices, anilist.get('banner'), 'AniList banner (low resolution)')
    return choices


def poster_choices(mal_id, mtype='tv', current=None):
    """Every poster for a show, the current one first."""
    choices = []
    if current:
        _add(choices, current, f'{_source_label(current)} (in use)')
    anilist = control.safe_call(anilist_images, mal_id, default={}, log_msg='AniList image fetch failed') or {}
    _add(choices, anilist.get('poster'), 'AniList')
    kitsu = control.safe_call(kitsu_images, mal_id, default={}, log_msg='Kitsu image fetch failed') or {}
    _add(choices, kitsu.get('poster'), 'Kitsu')
    own, series = _show_ids(mal_id)
    for ids, scope in ((own, ''), (series, ' (series)')):
        for name, art in _provider_art(ids, mtype):
            # Fanart.tv "thumb" images are landscape; only TMDb and TVDB thumbs are posters.
            if name != 'Fanart.tv':
                _add_many(choices, art.get('thumb'), f'{name}{scope}')
    return choices


# ═══════════════════════════════════════════════════════════════════════════
#  Per-show selections
# ═══════════════════════════════════════════════════════════════════════════

def get_selection(kind, mal_id, mal_ids=None, selections=None):
    """The URL chosen for a show (kind is 'fanart' or 'poster'), or ''."""
    if mal_ids is None:
        mal_ids = control.getStringList(f'{kind}.mal_ids')
        selections = control.getStringList(f'{kind}.selections')
    try:
        index = mal_ids.index(str(mal_id))
        return selections[index] if index < len(selections) else ''
    except (ValueError, IndexError, AttributeError):
        return ''


def set_selection(kind, mal_id, url):
    mal_ids = control.getStringList(f'{kind}.mal_ids')
    selections = control.getStringList(f'{kind}.selections')
    try:
        index = mal_ids.index(str(mal_id))
        while len(selections) <= index:
            selections.append('')
        selections[index] = url
    except ValueError:
        # Keep both lists aligned, so the new entry can't land in another show's slot.
        del selections[len(mal_ids):]
        selections.extend([''] * (len(mal_ids) - len(selections)))
        mal_ids.append(str(mal_id))
        selections.append(url)
    control.setStringList(f'{kind}.mal_ids', mal_ids)
    control.setStringList(f'{kind}.selections', selections)


def encode_selections(urls):
    """Join ticked URLs into one stored entry, separated by single spaces.

    Empty URLs and URLs containing '|' (Kodi's list separator) are dropped, literal
    spaces become %20 and duplicates are removed while keeping the order.
    """
    result = []
    for url in urls or []:
        if not url or '|' in url:
            continue
        url = url.replace(' ', '%20')
        if url not in result:
            result.append(url)
    return ' '.join(result)


def decode_selections(value):
    """Split a stored entry into its URLs. '' gives [] and an old single URL gives [url]."""
    return value.split() if value else []


def get_selections(kind, mal_id, mal_ids=None, selections=None):
    """The list of URLs ticked for a show, or [] for the default shuffle."""
    return decode_selections(get_selection(kind, mal_id, mal_ids, selections))


def set_selections(kind, mal_id, urls):
    set_selection(kind, mal_id, encode_selections(urls))


def toggle_selection(kind, mal_id, url):
    """Tick the URL if it is missing, otherwise untick it. Saves and returns the new list."""
    url = url.replace(' ', '%20')
    urls = get_selections(kind, mal_id)
    if url in urls:
        urls.remove(url)
    else:
        urls.append(url)
    set_selections(kind, mal_id, urls)
    return decode_selections(encode_selections(urls))


def pick_selected(value, fallback_list):
    """One random URL from the stored entry, else from the fallback list, else ''."""
    urls = decode_selections(value)
    if urls:
        return random.choice(urls)
    if fallback_list:
        return random.choice(fallback_list)
    return ''
