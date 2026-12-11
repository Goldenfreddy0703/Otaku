"""airing_info.py - Air dates of MAL episodes
=========================================
- Cached air dates come from the local episode cache only (no network requests).
- AniList can number episodes differently from MAL (e.g. MAL counts a pre-release
  special as episode 1), so AniList's next episode number is converted to MAL's
  by matching cached air dates (see mal_episode_number).
"""

import datetime
import pickle

from resources.lib.ui import control, database


def cached_air_date(mal_id, number):
    """Cached air date of a MAL episode as a date, or None."""
    try:
        row = database.get_episode(mal_id, number)
        aired = pickle.loads(row['kodi_meta'])['info']['aired']
        year, month, day = (int(part) for part in str(aired)[:10].split('-'))  # no strptime: unreliable in Kodi
        return datetime.date(year, month, day)
    except Exception:
        return None


def mal_episode_number(mal_id, anilist_episode, airing_at, search=3):
    """MAL number of the episode AniList says airs at airing_at.

    AniList can number episodes differently from MAL (e.g. MAL counts a
    pre-release special as episode 1). The cached episode list is matched by
    air date: AniList's number is kept when its cached date agrees or is
    unknown, otherwise a nearby episode airing that day is used. Returns None
    when no cached episode matches.
    """
    if not (mal_id and anilist_episode and airing_at):
        return anilist_episode
    try:
        airing_date = datetime.datetime.fromtimestamp(airing_at).date()
    except (OverflowError, OSError, ValueError, TypeError):
        return anilist_episode
    known = cached_air_date(mal_id, anilist_episode)
    if known is None or abs((known - airing_date).days) <= 1:
        return anilist_episode
    for offset in sorted(range(-search, search + 1), key=abs):
        number = anilist_episode + offset
        if offset and number > 0:
            date = cached_air_date(mal_id, number)
            if date is not None and abs((date - airing_date).days) <= 1:
                return number
    return None


def _recent_airings(anilist_id, before):
    from resources.lib.endpoints.anilist import Anilist
    return Anilist().get_recent_airings(anilist_id, before)


def episode_air_time(anilist_id, anilist_episode, next_episode, next_airing_at):
    """Broadcast start and length in seconds of an aired AniList episode, or (None, None).

    Only the few episodes before AniList's next airing one are looked up. The cache key
    includes next_airing_at, so the schedule is fetched again each time an episode starts.
    """
    try:
        back = int(next_episode) - int(anilist_episode)
    except (ValueError, TypeError):
        return None, None
    if not (anilist_id and next_airing_at) or not 1 <= back <= 5:
        return None, None
    for airing in database.get(_recent_airings, 24, anilist_id, next_airing_at) or []:
        if airing.get('episode') == int(anilist_episode):
            duration = airing.get('duration')
            return airing['airingAt'], duration * 60 if isinstance(duration, int) and duration > 0 else None
    return None, None


def format_air_time(timestamp):
    """Local time like '3:00 PM', or '15:00' with the 24-hour clock setting on."""
    moment = datetime.datetime.fromtimestamp(timestamp)
    if control.getBool('nextup.clock_24h'):
        return moment.strftime('%H:%M')
    return f"{moment.hour % 12 or 12}:{moment:%M} {'AM' if moment.hour < 12 else 'PM'}"
