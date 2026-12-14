"""airing_info.py - Air dates of MAL episodes
=========================================
- Cached air dates come from the local episode cache only (no network requests).
- AniList can number episodes differently from MAL (e.g. MAL counts a pre-release
  special as episode 1), so AniList's next episode number is converted to MAL's
  by matching cached air dates (see mal_episode_number).
"""

import datetime
import pickle

from resources.lib.ui import database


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
