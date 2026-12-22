"""seadex_select.py - Auto select a SeaDex release
===================================================
When the setting is on, playback goes straight to the show's SeaDex release. If SeaDex lists
several (or only uncached ones) the user picks one. SeaDex is searched on its own first; the other
providers are only searched when it has nothing.

The pick is kept in the same per-show memory as every other release (release_memory.py): the release
the user picked last for a show is the one it continues with. When that is a release from another
provider (picked with Source Select), auto select steps aside for the show and SmartPlay plays it.
"""

from resources.lib.ui import control, release_memory, source_utils

def _releases(sources):
    """One source per SeaDex torrent, cached first, then SeaDex's best releases."""
    unique = {}
    for source in sources:
        if source.get('provider') != 'seadex':
            continue
        current = unique.get(source['hash'])
        if current is None or (source.get('cached') and not current.get('cached')):
            unique[source['hash']] = source
    return sorted(unique.values(), key=lambda s: (not s.get('cached'), 'BEST' not in s['info']))


def releases(sources):
    """The SeaDex releases among the sources, cached first, then SeaDex's best releases."""
    return _releases(sources)


def automatic(mal_id, episode, found):
    """The release that plays without asking: the only one, or the show's release, if cached. Else None."""
    source = found[0] if len(found) == 1 else release_memory.find(mal_id, episode, found)
    return source if source and source.get('cached') else None


def _users_release(mal_id):
    """The show's release if the user picked it and SmartPlay continues with it, else None.

    An automatic play is remembered too (the release a show started with), but SeaDex doesn't step
    aside for a release the user never chose, and without SmartPlay nothing continues with it."""
    picked = release_memory.recall(mal_id)
    if picked and picked.get('picked', True) and control.getBool('general.smartplay'):
        return picked
    return None


def other_release(mal_id):
    """True when the show continues with a release the user picked from another provider."""
    picked = _users_release(mal_id)
    return bool(picked) and picked.get('provider') not in (None, 'seadex')


def _label(source):
    state = 'Cached' if source.get('cached') else 'Uncached'
    tags = ' '.join(i for i in source['info'] if i != 'SEADEX')
    return ' | '.join(filter(None, (state, source_utils.res[source['quality']], source['size'], tags, source['release_title'])))


def enabled():
    """SeaDex is searched only with a debrid service, like the other torrent providers."""
    return (control.getBool('provider.seadex') and control.getBool('seadex.autoselect')
            and any(control.enabled_debrid().values()))


def play_first(mal_id, episode, media_type, action_args):
    """Search SeaDex alone and play its release, before the other providers are searched.

    Returns True when playback was handled (played, or cancelled by the user), False when the normal
    search of all providers should run: no SeaDex release, the user asked for all releases, the show
    continues with a release from another provider, or the release failed. SeaDex's answer is cached,
    so the full search doesn't ask it again; when SeaDex didn't answer in time, the full search leaves it out.
    """
    if not enabled() or other_release(mal_id):
        return False
    from resources.lib import MetaBrowser
    # Without the search window (that looked like the normal search), behind the busy spinner. Kodi 21
    # closes its own spinner after half a second, so one is opened for the search.
    control.execute('ActivateWindow(busydialognocancel)')
    try:
        sources = MetaBrowser.get_sources(mal_id, episode, media_type, silent=True, only=('seadex',))
    finally:
        control.closeBusyDialog()
    if sources is None:
        control.playList.clear()
        return True
    return play(mal_id, sources, action_args)


def play(mal_id, sources, action_args):
    """Play the show's SeaDex release. Returns False when the normal source flow should run instead."""
    if not (control.getBool('provider.seadex') and control.getBool('seadex.autoselect')):
        return False
    episode = action_args.get('episode') or 1
    releases = _releases(sources)
    if not releases:
        return False
    control.closeBusyDialog()  # left up by the silent SeaDex search

    source = automatic(mal_id, episode, releases)
    if source is None:
        idx = control.select_dialog(control.lang(30544), [_label(s) for s in releases] + [control.lang(30545)])
        if idx == -1:
            control.playList.clear()
            return True
        if idx == len(releases):
            return False
        source = releases[idx]
        release_memory.remember(mal_id, episode, source)  # the user's pick: the show continues with it

    control.log(f"SeaDex: selected {source['release_title']}")
    from resources.lib.windows.resolver import Resolver
    xml_file = 'resolver_alt.xml' if control.getInt('general.dialog') in (5, 6) else 'resolver.xml'
    resolver = Resolver(xml_file, control.ADDON_PATH, actionArgs=action_args)
    if resolver.doModal([source], {}, False) or resolver.canceled:
        return True

    release_memory.forget(mal_id)
    control.notify(control.ADDON_NAME, control.lang(30546))
    return False
