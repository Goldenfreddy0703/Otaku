"""caught_up.py - New episodes for shows you had caught up on
=============================================================
A show counts as having new episodes when you have started it, had watched
every aired episode at some point, and episodes aired after that.

- Every time a list shows you caught up on a show (aired episodes all
  watched), the watched count is remembered as the show's caught-up point.
- While a show has aired episodes left and you have watched at least up to
  its caught-up point, all of them count as new.
- Shows without a caught-up point yet (caught up before this was
  remembered) count as new when the next episode aired after you last
  updated the show on your list: by its cached air date, or for a single
  new episode of a weekly show, one week before AniList's next air time.
  A match is remembered as the caught-up point.
"""

import datetime
import json
import os

from resources.lib.ui import control
from resources.lib.ui.airing_info import cached_air_date

_PATH = os.path.join(control.dataPath, 'caught_up.json')
_WEEK = 7 * 24 * 3600
_state = None


def _load():
    global _state
    if _state is None:
        try:
            with open(_PATH, encoding='utf-8') as f:
                _state = json.load(f)
        except (OSError, ValueError):
            _state = {}
    return _state


def _remember(mal_id, watched):
    state = _load()
    key = str(mal_id)
    if state.get(key) == watched:
        return
    state[key] = watched
    try:
        tmp = f'{_PATH}.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(state, f)
        os.replace(tmp, _PATH)
    except OSError:
        pass


def _parse_time(value):
    """MAL's ISO 8601 updated_at as an aware datetime, or None."""
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00'))  # no strptime: unreliable in Kodi
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.timezone.utc)


def _aired_after_update(mal_id, watched, unwatched, updated_at, next_airing_at):
    updated = _parse_time(updated_at)
    if updated is None:
        return False
    aired = cached_air_date(mal_id, watched + 1)
    if aired is not None:
        return aired > updated.astimezone().date()
    if unwatched == 1 and next_airing_at:
        return next_airing_at - _WEEK > updated.timestamp()
    return False


def new_episodes(mal_id, watched, unwatched, updated_at=None, next_airing_at=None):
    """Aired episodes you haven't watched since catching up, or 0.

    unwatched is None when the aired count is unknown: nothing is counted or
    remembered then, since you may or may not be caught up.
    """
    if not mal_id or not watched or watched <= 0 or unwatched is None:
        return 0
    if unwatched <= 0:
        _remember(mal_id, watched)
        return 0
    point = _load().get(str(mal_id))
    if isinstance(point, int) and watched >= point:
        return unwatched
    if point is None and _aired_after_update(mal_id, watched, unwatched, updated_at, next_airing_at):
        _remember(mal_id, watched)
        return unwatched
    return 0
