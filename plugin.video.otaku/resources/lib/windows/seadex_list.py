"""seadex_list.py - The list shown when SeaDex has several releases for a show
===============================================================================
Laid out like a movie details page: the show's poster with the releases listed under it (group, Best or
Alt, Dual Audio and size for each, so they can be compared at once), the show's SeaDex notes in full on
the right, and the selected release's details below them: its tags (coloured as on releases.moe) and
what they mean, the release title and whether it is cached.
"""

import re

import xbmcgui

from resources.lib.ui import control, source_utils
from resources.lib.windows.base_window import BaseWindow

_GROUP = re.compile(r'^\s*\[([^\]]+)\]')
_RESOLUTION = re.compile(r'4k|2160|216o|1080|1o80|108o|1o8o|720|72o|480', re.IGNORECASE)  # what getQuality recognises, and 480
_SHOWN = {'SEADEX', 'BEST', 'BATCH', 'DUAL-AUDIO'}  # shown as badges, or true for every SeaDex release

# What SeaDex's tags mean, in releases.moe's words (ThaUnknown/releases-moe, MIT licence)
_TAG_INFO = {
    'Dolby Vision': 'This release is Dolby Vision Profile 5 which will not display correctly on unsupported setups.',
    'HDR': 'This release is HDR which will not display correctly on unsupported setups.',
    'Deband Required': 'This release requires the use of MPV Deband (Press b). If you cannot deband, get the alt release.',
    'Deband Recommended': 'This release recommends the use of MPV Deband (Press b). If you cannot deband, still get this release.',
    'YUV444P': 'This release is encoded in YUV444P which has poor hardware support, make sure your device can play it properly or get the alt release.',
    'Patch Required': 'This release requires you to download an external patch to fix issues.',
    'Misplaced Special': 'This release has specials at the top of the file list, make sure you watch the episodes in the correct order.',
    'VFR': 'This release has a variable framerate, your screen should be set to a multiple of 120hz or use VRR to display it correctly.',
}


def pick(mal_id, releases):
    """Index of the release picked, len(releases) for "Show all sources", -1 when the list was left."""
    window = SeaDexList('seadex_select.xml', control.ADDON_PATH, actionArgs={'mal_id': mal_id}, releases=releases)
    window.doModal()
    picked = window.picked
    del window
    return picked


def _info(source):
    """Size, resolution and the other release info: '38.25 GB · 1080p · HEVC'."""
    tags = ' '.join(i for i in source['info'] if i not in _SHOWN)
    # Without a resolution in its name a release counts as 480p; that guess isn't shown
    resolution = source_utils.res[source['quality']] if _RESOLUTION.search(str(source['release_title'])) else ''
    return '  ·  '.join(filter(None, (source.get('size'), resolution, tags)))


def _short_size(size):
    """'412.73 GB' -> '413 GB', '27.04 GB' -> '27.0 GB': fits the release list."""
    match = re.match(r'([\d.]+)\s*(\w+)', size or '')
    if not match:
        return size or ''
    number = float(match.group(1))
    return f'{number:.0f} {match.group(2)}' if number >= 100 else f'{number:.1f} {match.group(2)}'


def _status(source):
    debrid = source.get('debrid_provider') or ''
    return control.lang(30629 if source.get('cached') else 30630) % debrid if debrid else ''


def _item(source):
    seadex = source.get('seadex') or {}
    title = str(source['release_title'])
    group = seadex.get('group') or (_GROUP.match(title).group(1) if _GROUP.match(title) else title)
    tags = [str(t) for t in seadex.get('tags') or []]
    item = xbmcgui.ListItem(group)
    item.setProperties({
        'group': group,
        'size': source.get('size') or '',
        'size_short': _short_size(source.get('size')),
        'best': 'true' if seadex.get('best', 'BEST' in source['info']) else 'false',
        'dual': 'true' if seadex.get('dual', 'dual audio' in title.lower()) else '',
        'tag1': tags[0] if tags else '',
        'tag2': tags[1] if len(tags) > 1 else '',
        'tag3': ', '.join(tags[2:]),
        'taginfo': '\n'.join(f'[B]{t}[/B]: {_TAG_INFO[t]}' if t in _TAG_INFO else f'[B]{t}[/B]' for t in tags),
        'info': _info(source),
        'release': title,
        'status': _status(source),
    })
    return item


class SeaDexList(BaseWindow):
    def __init__(self, xml_file, location, actionArgs=None, releases=None):
        super().__init__(xml_file, location, actionArgs=actionArgs)
        self.releases = releases or []
        self.picked = -1
        notes = next((s['seadex']['notes'] for s in self.releases if (s.get('seadex') or {}).get('notes')), '')
        self.setProperty('seadex.notes', notes or control.lang(30622))
        # Texts set here, not as $ADDON[...] in the XML: that names the add-on ID, which differs for Otaku's testing version
        for name, string in (('heading', 30544), ('l_group', 30623), ('l_release', 30624), ('l_tags', 30625),
                             ('l_status', 30626), ('footer', 30627), ('all_text', 30628)):
            self.setProperty(f'seadex.{name}', control.lang(string))

    def onInit(self):
        items = [_item(s) for s in self.releases]
        show_all = xbmcgui.ListItem(control.lang(30545))
        show_all.setProperty('all', 'true')
        releases = self.getControl(1000)
        releases.reset()
        releases.addItems(items + [show_all])
        self.setFocusId(1000)

    def onClick(self, control_id):
        if control_id == 1000:
            self.picked = self.getControl(1000).getSelectedPosition()
            self.close()

    def onAction(self, action):
        if action.getId() in (92, 10):  # back, escape
            self.picked = -1
            self.close()
