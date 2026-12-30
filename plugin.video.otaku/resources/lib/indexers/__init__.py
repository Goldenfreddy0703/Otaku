import pickle

from datetime import date
from functools import partial
from resources.lib import endpoints
from resources.lib.ui import database, control, utils


def get_eps_watched(mal_id, kodi_meta):
    """Episodes watched, for marking an episode list.

    With ``interface.watchlist.data`` on, the tracker's count wins over the local copy, so progress
    made on another device shows here too. The local copy is updated to match and is used when no
    tracker has the show.
    """
    eps_watched = kodi_meta.get('eps_watched')
    if not control.getBool('interface.watchlist.data'):
        return eps_watched
    from resources.lib.WatchlistFlavor import WatchlistFlavor
    tracker = WatchlistFlavor.get_merged_watchlist_eps_watched(mal_id)
    if tracker is None:
        return eps_watched
    if str(tracker) != str(eps_watched):
        kodi_meta['eps_watched'] = tracker
        database.update_kodi_meta(mal_id, kodi_meta)
    return tracker


def parse_episodes(res, eps_watched, dub_data=None):
    parsed = pickle.loads(res['kodi_meta'])
    # Stored rows keep the mark from when they were fetched, so follow the current count both ways
    if eps_watched not in (None, ''):
        if int(eps_watched) >= res['number']:
            parsed['info']['playcount'] = 1
        else:
            parsed['info'].pop('playcount', None)
    if control.getBool('interface.cleantitles') and parsed['info'].get('playcount') != 1:
        parsed['info']['title'] = f'Episode {res["number"]}'
        parsed['info']['plot'] = None
    code = endpoints.get_second_label(parsed['info'], dub_data, res['filler'])
    parsed['info']['code'] = code
    return parsed


def process_episodes(episodes, eps_watched, dub_data=None):
    mapfunc = partial(parse_episodes, eps_watched=eps_watched, dub_data=dub_data)
    # Parallelize episode parsing for faster processing
    all_results = utils.parallel_process(episodes, mapfunc)
    return all_results


def stored_episodes(mal_id):
    """The stored episodes of a show, for when no source answers. [] when there are none."""
    episodes = database.get_episode_list(mal_id)
    if not episodes:
        return []
    kodi_meta = pickle.loads(database.get_show(mal_id)['kodi_meta'])
    dub_data = process_dub(mal_id, kodi_meta['ename']) if control.getBool('jz.dub') else None
    return process_episodes(episodes, get_eps_watched(mal_id, kodi_meta), dub_data)


def finish_refresh(mal_id, refreshed, stored, eps_watched, dub_data, update_time):
    """Episode list after a refresh: the refreshed episodes plus the stored ones the source left out, in order.

    A source that answers with fewer episodes than are stored must not shrink the list.
    """
    have = {ep['info']['episode'] for ep in refreshed}
    kept = process_episodes([row for row in stored if row['number'] not in have], eps_watched, dub_data)
    kept = [ep for ep in kept if not should_hide_unaired_episode(ep['info'].get('aired'))]
    database.set_episodes_checked(mal_id, update_time)
    return sorted(refreshed + kept, key=lambda ep: ep['info']['episode'])


def process_dub(mal_id, ename):
    update_time = date.today().isoformat()
    if not (show_data := database.get_show_data(mal_id)) or show_data['last_updated'] != update_time:
        if control.getInt('jz.dub.api') == 0:
            from resources.lib.endpoints import teamup
            dub_data = teamup.get_dub_data(mal_id, ename)
            data = {"dub_data": dub_data}
            database.update_show_data(mal_id, data, update_time)
        else:
            from resources.lib.endpoints import animeschedule
            dub_data = animeschedule.get_dub_time(mal_id)
            data = {"dub_data": dub_data}
            database.update_show_data(mal_id, data, update_time)
    else:
        dub_data = pickle.loads(show_data['data'])['dub_data']
    return dub_data


def get_diff(episodes_0):
    import datetime
    update_time = datetime.date.today().isoformat()
    try:
        last_updated = datetime.datetime.strptime(episodes_0.get('last_updated'), "%Y-%m-%d")
    except:
        import time
        control.log('Unsupported strptime using fromtimestamp', 'warning')
        last_updated = datetime.datetime.fromtimestamp(time.mktime(time.strptime(episodes_0.get('last_updated'), '%Y-%m-%d')))
    diff = (datetime.datetime.today() - last_updated).days
    return update_time, diff


def _parse_date(value):
    """date from 'YYYY-MM-DD' (extra text after the day is ignored), None when it isn't one."""
    # Not strptime: it breaks in Kodi on the Pi
    try:
        year, month, day = str(value)[:10].split('-')
        return date(int(year), int(month), int(day))
    except (ValueError, TypeError):
        return None


def refresh_due(kodi_meta, episodes):
    """Whether the stored episodes of a show should be fetched again.

    A show is new while its first episode aired less than 14 days ago or has yet to air: then every day,
    whatever its status. Otherwise every ``interface.check.updates`` days, and never for finished shows.
    """
    today = date.today()
    checked = [d for d in (_parse_date(ep['last_updated']) for ep in episodes) if d]
    days = (today - max(checked)).days if checked else None
    if days is not None and days < 1:
        return False
    limit = control.getInt('interface.check.updates')
    aired = [_parse_date(pickle.loads(ep['kodi_meta'])['info'].get('aired')) for ep in episodes]
    aired = [d for d in aired if d]
    if aired and (today - min(aired)).days < 14:
        limit = 1
    elif kodi_meta.get('status') in ("FINISHED", "Finished Airing"):
        return False
    return days is None or days >= limit


def should_hide_unaired_episode(aired_date_str):
    """
    Check if an episode should be hidden based on aired date and interface.aired_episodes setting.
    Returns True if episode is unaired and should be hidden, False otherwise.
    """
    import datetime
    if not control.getBool('interface.aired_episodes'):
        return False

    if not aired_date_str:
        return False

    try:
        # Parse the aired date with fallback for compatibility
        try:
            aired_date = datetime.datetime.strptime(aired_date_str[:10], '%Y-%m-%d')
        except:
            import time
            aired_date = datetime.datetime.fromtimestamp(time.mktime(time.strptime(aired_date_str[:10], '%Y-%m-%d')))

        today = datetime.datetime.now()
        return aired_date > today
    except (ValueError, TypeError, AttributeError, Exception):
        # If date parsing fails, show the episode anyway
        return False


def refresh_season(mal_id, episodes):
    """Season for a show being refreshed, moving its stored episodes if it changed."""
    stored_season = episodes[0]['season']
    kodi_meta = pickle.loads(database.get_show(mal_id)['kodi_meta'])
    season, source = utils.resolve_season([kodi_meta.get('name'), kodi_meta.get('ename')], mal_id)
    if source == 'default':
        return stored_season
    if season != stored_season:
        database.update_show_season(mal_id, season)
    return season


def update_database(mal_id, update_time, res, url, image, info, season, episode, episodes, title, fanart, poster, clearart, clearlogo, dub_data, filler, anidb_ep_id=None):
    code = endpoints.get_second_label(info, dub_data)
    if not code and control.getBool('jz.filler'):
        filler = code = control.colorstr(filler, color="red") if filler == 'Filler' else filler
    info['code'] = code
    landscape = None
    banner = None

    parsed = utils.allocate_item(title, f"play/{url}", False, True, [], image, info, fanart, poster, landscape, banner, clearart, clearlogo)
    kodi_meta = pickle.dumps(parsed)
    if not episodes or len(episodes) <= episode or kodi_meta != episodes[episode - 1]['kodi_meta']:
        database.update_episode(mal_id, season, episode, update_time, kodi_meta, filler, anidb_ep_id)

    if control.getBool('interface.cleantitles') and info.get('playcount') != 1:
        parsed['info']['title'] = f'Episode {episode}'
        parsed['info']['plot'] = None
    return parsed
