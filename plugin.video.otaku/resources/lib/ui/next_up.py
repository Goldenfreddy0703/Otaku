import datetime
import time

import xbmc

from resources.lib.ui import control

DAYS = ['MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY', 'SATURDAY', 'SUNDAY']


def settings():
    return {
        'label_style': control.getInt('nextup.label_style') or 0,
        'sort': control.getInt('nextup.sort') or 0,
        'include_upcoming': bool(control.getBool('nextup.include_upcoming')),
        'date_color': control.getSetting('nextup.date_color') or 'magenta',
        'episode_color': control.getSetting('nextup.episode_color') or 'cyan'
    }


def _parse_date(aired):
    if not aired:
        return None
    # Parse by hand: datetime.strptime fails intermittently in Kodi's embedded Python
    # on Linux (notably in worker threads), which turned dated episodes into "TBA".
    try:
        year, month, day = (int(part) for part in str(aired)[:10].split('-'))
        return datetime.date(year, month, day)
    except (ValueError, TypeError):
        return None


def long_air_date(aired, airing_at=None):
    """Localized long date like 'Sunday December 6, 2026', or '' without a valid date.

    With airing_at (Unix time of an upcoming episode) the date is local and the air time follows:
    'Sunday December 13, 2026, 3:00 AM'.
    """
    if airing_at:
        from resources.lib.ui import airing_info
        date = datetime.datetime.fromtimestamp(airing_at).date()
        time = airing_info.format_air_time(airing_at)
    else:
        date, time = _parse_date(aired), None
    if not date:
        return ''
    weekday = xbmc.getLocalizedString(11 + date.weekday())  # Kodi strings 11-17 are Monday..Sunday
    month = xbmc.getLocalizedString(20 + date.month)  # Kodi strings 21-32 are January..December
    text = f'{weekday} {month} {date.day}, {date.year}'
    return f'{text}, {time}' if time else text


def is_unaired(aired, episode_num, not_yet_aired=False, next_airing_episode=None, today=None, airs_until=None, now=None):
    # With a known broadcast end (start + runtime) the episode is upcoming until it has finished airing.
    if airs_until:
        return (now or time.time()) < airs_until
    today = today or datetime.date.today()
    date = _parse_date(aired)
    # A known date more than a day ahead is upcoming, whatever AniList's numbering says.
    if date and (date - today).days > 1:
        return True
    # AniList's next airing episode is authoritative: anything before it has aired,
    # even when metadata providers have not listed the episode yet.
    try:
        if next_airing_episode and int(episode_num) < int(next_airing_episode):
            return False
    except (ValueError, TypeError):
        pass
    if date:
        if date <= today:
            return False
        return True
    if not_yet_aired:
        return True
    try:
        if next_airing_episode and int(episode_num) >= int(next_airing_episode):
            return True
    except (ValueError, TypeError):
        pass
    return False


def format_air_date(aired, today=None, airing_at=None, with_time=True):
    """'TODAY', 'TOMORROW', a weekday or the date; with airing_at the local air time follows: 'TODAY 8:00 PM'."""
    if airing_at:
        from resources.lib.ui import airing_info
        date = datetime.datetime.fromtimestamp(airing_at).date()
        air_time = airing_info.format_air_time(airing_at) if with_time else None
    else:
        date, air_time = _parse_date(aired), None
    if not date:
        return ''
    today = today or datetime.date.today()
    delta = (date - today).days
    if delta == -1:
        text = 'YESTERDAY'
    elif delta == 0:
        text = 'TODAY'
    elif delta == 1:
        text = 'TOMORROW'
    elif 2 <= delta <= 6:
        text = DAYS[date.weekday()]
    else:
        text = f'{date.year}-{date.month}-{date.day}'
    return f'{text} {air_time}' if air_time else text


def build_label(season, episode, title, aired, unaired, clean=False, settings=None, airing_at=None):
    s = settings or globals()['settings']()
    label = f'[COLOR {s["episode_color"]}]S{season} E{episode}[/COLOR]'
    # Only upcoming episodes get a day prefix; aired ones already show the date in the info panel.
    # The air time stays out of the label (it is in the AiredDate footer) to keep the title short.
    if unaired:
        date_text = format_air_date(aired, airing_at=airing_at, with_time=False) or 'TBA'
        label = f'[COLOR {s["date_color"]}]{date_text}[/COLOR] {label}'
    if not clean and title:
        label += f' - {title}'
    return label


def sort_items(items):
    aired = []
    undated = []
    upcoming = []
    for item in items:
        date = item.get('nextup_aired') or ''
        if item.get('nextup_unaired'):
            upcoming.append(item)
        elif date:
            aired.append(item)
        else:
            undated.append(item)
    aired.sort(key=lambda i: i['nextup_aired'], reverse=True)
    upcoming.sort(key=lambda i: (not i.get('nextup_aired'), i.get('nextup_aired') or '', i.get('nextup_airs_at') or 0))
    return aired + undated + upcoming
