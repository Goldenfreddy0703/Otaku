"""scores.py - Scores from the sources the user turned on
========================================================
Each list fills in the score its own API returns (MAL from the MAL API and the
MAL watchlist, AniList from AniList, and so on). With score sources turned on
in settings, every list item gets a score from each of them:

- Show rows (shows, movies) get each source's show score; episode rows (episode
  lists, Next Up) get each source's score for that episode, never the show's.
- info['scores'] = {'MAL': 7.8, 'AniList': None, ...}, in settings order, which
  set_videotags exposes as ListItem.Property(Rating.MAL) and so on: "7.8", or
  "-" when the source has no score for it.
- AniList and Kitsu are left out on episode rows: they have no episode scores.
- info['rating'] becomes the first source with a score, so skins that only read
  ListItem.Rating still show one consistent score.

Fetching:
- AniList and Kitsu show scores come in batches.
- MAL show scores take one request per show, MAL episode scores one request
  per 100 episodes; at most MAX_MAL_FETCHES of these per list.
- AniDB episode ratings come from AniZip, one request per show.
- AniDB show ratings take an AniDB request per show, and AniDB allows one every
  4 seconds, so at most MAX_ANIDB_FETCHES per list. Episode ratings that come
  with those requests (or an AniDB episode list) are stored too.
- A source with no ID for a show (none in the mappings) is left out for it. IDs
  missing from the mappings DB come from AniZip, at most MAX_MAPPING_FETCHES
  per list.
- Everything is cached, including "no score" results. A source that hasn't been
  fetched yet (allowance used up, service down) is left out until a later load
  fetches it, and the first failure stops that source for the rest of the list.
"""

import ast
import json

from concurrent.futures import ThreadPoolExecutor

from resources.lib.ui import client, control, database

# Score sources in display order: (name, setting, has show scores, has episode scores)
SOURCES = (
    ('MAL', 'general.score.mal', True, True),
    ('AniList', 'general.score.anilist', True, False),
    ('Kitsu', 'general.score.kitsu', True, False),
    ('AniDB', 'general.score.anidb', True, True),
)
CACHE_HOURS = 24
ANIDB_CACHE_HOURS = 72  # AniDB asks clients not to fetch the same anime more than once a day
MAX_MAL_FETCHES = 10
MAX_ANIDB_FETCHES = 2
MAX_ANIZIP_FETCHES = 30
MAX_MAPPING_FETCHES = 10
TIMEOUT = 5
ANIDB_MAX_WAIT = 4  # seconds a list waits for an AniDB slot before leaving AniDB to a later load
MAL_EPISODES_PER_PAGE = 100

ANILIST_URL = 'https://graphql.anilist.co'
ANIZIP_URL = 'https://api.ani.zip/mappings'
KITSU_URL = 'https://kitsu.io/api/edge/anime'

_ANILIST_QUERY = '''
query ($ids: [Int]) {
  Page(perPage: 50) {
    media(idMal_in: $ids, type: ANIME) { idMal averageScore stats { scoreDistribution { amount } } }
  }
}'''


def enabled_sources():
    """Score sources turned on in settings; empty to keep each list's own scores."""
    return [source for source in SOURCES if control.getBool(source[1])]


def apply_preferred(video_data):
    """Add each enabled source's score to list items, in place."""
    sources = enabled_sources()
    if not sources:
        return
    shows, episodes = {}, {}
    for item in video_data:
        info = (item or {}).get('info') or {}
        mal_id = str((info.get('UniqueIDs') or {}).get('mal_id') or '')
        if not mal_id.isdigit():
            continue
        if info.get('mediatype') == 'episode':
            if control.safe_call(int, info.get('episode')):
                episodes.setdefault(mal_id, []).append(info)
        else:
            shows.setdefault(mal_id, []).append(info)
    if not shows and not episodes:
        return

    budget = {'MAL': MAX_MAL_FETCHES, 'AniDB': MAX_ANIDB_FETCHES, 'AniZip': MAX_ANIZIP_FETCHES, 'Mappings': MAX_MAPPING_FETCHES}
    show_scores = {name: _show_scores(name, shows, budget) for name, _, for_shows, _ in sources if for_shows and shows}
    episode_scores = {name: _episode_scores(name, episodes, budget) for name, _, _, for_episodes in sources if for_episodes and episodes}

    names = [name for name, _, _, _ in sources]
    for mal_id, infos in shows.items():
        found = {name: by_show[mal_id] for name, by_show in show_scores.items() if mal_id in by_show}
        for info in infos:
            _set_scores(info, found, keep_from=names)
    for mal_id, infos in episodes.items():
        for info in infos:
            number = int(info['episode'])
            found = {name: by_show[mal_id].get(number, (0, 0)) for name, by_show in episode_scores.items() if mal_id in by_show}
            # An episode's own rating may be the show's score (e.g. Next Up falls back to it), so it's never kept
            _set_scores(info, found, keep_from=())


def _set_scores(info, found, keep_from):
    """
    found: {source: (score, votes)} in settings order, score 0 when the source has none.
    keep_from: sources whose score an item keeps while nothing has been fetched for it yet.
    """
    if not found:
        rating = info.get('rating')
        if not (isinstance(rating, dict) and rating.get('source') in keep_from):
            info.pop('rating', None)
        return  # nothing fetched yet
    info['scores'] = {source: score or None for source, (score, _) in found.items()}
    scored = [(source, score, votes) for source, (score, votes) in found.items() if score]
    if scored:
        source, score, votes = scored[0]
        info['rating'] = {'score': score, 'votes': votes, 'source': source}
    else:
        info.pop('rating', None)  # no score from any enabled source


def _show_scores(source, shows, budget):
    """{mal_id: (score, votes)} for the shows this source has an answer for."""
    found = {}
    for mal_id, infos in shows.items():
        # Reuse the list's own score when it comes from this source
        rating = infos[0].get('rating')
        if isinstance(rating, dict) and rating.get('source') == source and rating.get('score'):
            found[mal_id] = (rating['score'], rating.get('votes', 0))
    missing = [mal_id for mal_id in shows if mal_id not in found]
    if missing:
        found.update(control.safe_call(get_show_scores, source, missing, budget, default={}, log_msg=f'{source} score lookup failed'))
    return found


def _episode_scores(source, episodes, budget):
    """{mal_id: {episode: (score, votes)}} for the shows this source has an answer for."""
    if source == 'AniDB':
        _prefetch_anizip(list(episodes), budget)
    found = {}
    for mal_id, infos in episodes.items():
        numbers = {int(info['episode']) for info in infos}
        scores = control.safe_call(get_episode_scores, source, mal_id, numbers, budget, log_msg=f'{source} episode score lookup failed')
        if scores is not None:
            found[mal_id] = scores
    return found


# ═══════════════════════════════════════════════════════════════════════════
#  Lookups (cached)
# ═══════════════════════════════════════════════════════════════════════════

def _hours(source):
    return ANIDB_CACHE_HOURS if source == 'AniDB' else CACHE_HOURS


def _cached_many(keys, hours):
    """{key: value} for the keys with a fresh cache entry, read in one query."""
    found = {}
    for key, row in database.cache_get_many(keys).items():
        if database.is_cache_valid(row['date'], hours):
            value = control.safe_call(ast.literal_eval, row['value'])
            if value is not None:
                found[key] = value
    return found


def _cached(key, hours=CACHE_HOURS):
    return _cached_many([key], hours).get(key)


def _store(key, value):
    database.cache_insert(key, repr(value))


def store_anidb(mal_id, show, episodes):
    """Cache AniDB ratings that came with another AniDB request (e.g. its episode list)."""
    _store(f'score_AniDB_{mal_id}', show)
    _store(f'episode_scores_AniDB_{mal_id}', episodes)


def _spend(budget, source):
    """Take one network fetch from this list's allowance for a source."""
    if budget.get(source, 0) <= 0:
        return False
    budget[source] -= 1
    return True


def get_show_scores(source, mal_ids, budget):
    """{mal_id: (score out of 10, votes)}; (0, 0) when the source has no score, missing when not fetched."""
    keys = {f'score_{source}_{mal_id}': mal_id for mal_id in mal_ids}
    cached = _cached_many(keys, _hours(source))
    scores = {keys[key]: tuple(value) for key, value in cached.items()}
    missing = [mal_id for mal_id in mal_ids if mal_id not in scores]
    if missing:
        fetch = {'MAL': _fetch_mal, 'AniList': _fetch_anilist, 'Kitsu': _fetch_kitsu, 'AniDB': _fetch_anidb_shows}[source]
        for mal_id, value in fetch(missing, budget).items():
            _store(f'score_{source}_{mal_id}', value)
            scores[mal_id] = value
    return scores


def get_episode_scores(source, mal_id, numbers, budget):
    """{episode: (score out of 10, votes)} covering the given episode numbers, or None when not fetched."""
    if source == 'MAL':
        pages = sorted({(number - 1) // MAL_EPISODES_PER_PAGE + 1 for number in numbers})
        keys = {f'episode_scores_MAL_{mal_id}_{page}': page for page in pages}
        cached = _cached_many(keys, CACHE_HOURS)
        scores = {}
        for key, page in keys.items():
            if key not in cached:
                cached[key] = _fetch_mal_episodes(mal_id, page, budget)
                if cached[key] is None:
                    return None
                _store(key, cached[key])
            scores.update(cached[key])
        return scores
    if source == 'AniDB':
        return _cached(f'episode_scores_AniDB_{mal_id}')  # filled by _prefetch_anizip
    return None


def _fetch_anilist(mal_ids, budget):
    found = {}
    for start in range(0, len(mal_ids), 50):
        chunk = mal_ids[start:start + 50]
        response = client.post(ANILIST_URL, json_data={'query': _ANILIST_QUERY, 'variables': {'ids': [int(i) for i in chunk]}}, timeout=TIMEOUT)
        media = (((control.safe_json(response) or {}).get('data') or {}).get('Page') or {}).get('media')
        if media is None:
            control.log('AniList score fetch failed', 'warning')
            break  # try again next time
        found.update({mal_id: (0, 0) for mal_id in chunk})
        for m in media:
            if str(m.get('idMal')) in found and m.get('averageScore'):
                votes = sum(s.get('amount') or 0 for s in ((m.get('stats') or {}).get('scoreDistribution') or []))
                found[str(m['idMal'])] = (m['averageScore'] / 10.0, votes)
    return found


def _mal_get(path, budget):
    """
    JSON from the MAL API, within this list's allowance and the 3 requests/second limit.

    Returns the response, {'status': 404, ...} for a show or page MAL doesn't have, or
    None when the request failed; a failure stops MAL lookups for the rest of the list.
    """
    if not _spend(budget, 'MAL'):
        return None
    from resources.lib.indexers.jikanmoe import JikanAPI
    JikanAPI._throttle_3req_per_second()
    body = client.request(f'{control.MAL_API_BASE_URL}{path}', error=True, timeout=TIMEOUT)
    result = control.safe_call(json.loads, body) if body else None
    if not isinstance(result, dict) or ('data' not in result and str(result.get('status')) != '404'):
        control.log(f'MAL score fetch failed: {path}', 'warning')
        budget['MAL'] = 0
        return None
    return result


def _fetch_mal(mal_ids, budget):
    found = {}
    for mal_id in mal_ids:
        result = _mal_get(f'/anime/{mal_id}', budget)
        if result is None:
            break  # out of allowance or MAL API down: try again next time
        data = result.get('data') or {}
        score = data.get('score')
        found[mal_id] = (float(score), int(data.get('scored_by') or 0)) if score else (0, 0)
    return found


def _fetch_mal_episodes(mal_id, page, budget):
    """{episode: (score, 0)} for one page of episodes. MAL's 1-5 poll averages are doubled to match show scores."""
    result = _mal_get(f'/anime/{mal_id}/episodes?page={page}', budget)
    if result is None:
        return None
    return {ep['mal_id']: (round(float(ep['score']) * 2, 2), 0)
            for ep in result.get('data') or [] if isinstance(ep.get('mal_id'), int) and ep.get('score')}


def _mapped_id(mal_id, key, budget):
    """
    The show's ID for another source, or None when there's none (or it wasn't looked up).

    IDs missing from the mappings DB come from AniZip, within this list's allowance;
    the first miss stops these lookups for the rest of the list.
    """
    ids = database.get_mappings(mal_id, 'mal_id', fallback=False)
    if not ids and _spend(budget, 'Mappings'):
        ids = database.get_mappings(mal_id, 'mal_id')
        if not ids:
            budget['Mappings'] = 0
    return (ids or {}).get(key)


def _fetch_anidb(mal_id, budget):
    """Fetch and cache AniDB's show and episode ratings; None when not fetched."""
    if not _spend(budget, 'AniDB'):
        return None
    from resources.lib.indexers.anidb import ANIDBAPI
    ratings = ANIDBAPI().get_ratings(mal_id, max_wait=ANIDB_MAX_WAIT)
    if ratings is None:
        budget['AniDB'] = 0  # down or banned: don't try again this list
        return None
    store_anidb(mal_id, *ratings)
    return ratings


def _fetch_anidb_shows(mal_ids, budget):
    found = {}
    for mal_id in mal_ids:
        if budget['AniDB'] <= 0:
            break
        if not _mapped_id(mal_id, 'anidb_id', budget):
            continue
        result = _fetch_anidb(mal_id, budget)
        if result is None:
            break
        found[mal_id] = result[0]
    return found


def _prefetch_anizip(mal_ids, budget):
    """Cache AniDB episode ratings from AniZip for the shows that aren't cached yet, a few at a time."""
    cached = _cached_many([f'episode_scores_AniDB_{mal_id}' for mal_id in mal_ids], CACHE_HOURS)
    missing = [mal_id for mal_id in mal_ids if f'episode_scores_AniDB_{mal_id}' not in cached]
    missing = missing[:max(budget['AniZip'], 0)]
    budget['AniZip'] -= len(missing)
    if not missing:
        return
    # One request first, so a down AniZip costs one timeout rather than one per show
    if not _fetch_anizip_episodes(missing[0]):
        budget['AniZip'] = 0
        return
    with ThreadPoolExecutor(max_workers=5) as executor:
        list(executor.map(_fetch_anizip_episodes, missing[1:]))


def _fetch_anizip_episodes(mal_id):
    return control.safe_call(_fetch_anizip, mal_id, default=False, log_msg=f'AniZip score lookup failed for {mal_id}')


def _fetch_anizip(mal_id):
    """Fetch and cache AniDB's {episode: (score, 0)} from AniZip; False when the request failed."""
    body = client.request(f'{ANIZIP_URL}?mal_id={mal_id}', error=True, timeout=TIMEOUT)
    result = control.safe_call(json.loads, body) if body else None
    if result == 'Not Found':
        result = {}  # AniZip doesn't know this show (a 404): no scores
    if not isinstance(result, dict):
        control.log(f'AniZip score fetch failed for {mal_id}', 'warning')
        return False
    scores = {}
    for number, episode in (result.get('episodes') or {}).items():
        rating = control.safe_call(float, episode.get('rating')) if isinstance(episode, dict) else None
        if number.isdigit() and rating:
            scores[int(number)] = (rating, 0)
    _store(f'episode_scores_AniDB_{mal_id}', scores)
    return True


def _fetch_kitsu(mal_ids, budget):
    found, kitsu_to_mal = {}, {}
    for mal_id in mal_ids:
        kitsu_id = _mapped_id(mal_id, 'kitsu_id', budget)
        if kitsu_id:
            kitsu_to_mal.setdefault(str(kitsu_id), []).append(mal_id)
    ids = list(kitsu_to_mal)
    for start in range(0, len(ids), 20):
        chunk = ids[start:start + 20]
        params = {'filter[id]': ','.join(chunk), 'fields[anime]': 'averageRating,userCount', 'page[limit]': 20}
        response = client.get(KITSU_URL, params=params, headers={'Accept': 'application/vnd.api+json'}, timeout=TIMEOUT)
        data = (control.safe_json(response) or {}).get('data')
        if data is None:
            control.log('Kitsu score fetch failed', 'warning')
            break  # try again next time
        scores = {}
        for entry in data:
            attributes = entry.get('attributes') or {}
            rating = control.safe_call(float, attributes.get('averageRating'))
            if rating:
                scores[str(entry.get('id'))] = (rating / 10, int(attributes.get('userCount') or 0))
        for kitsu_id in chunk:
            for mal_id in kitsu_to_mal[kitsu_id]:
                found[mal_id] = scores.get(kitsu_id, (0, 0))
    return found
