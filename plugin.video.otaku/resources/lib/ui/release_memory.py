"""release_memory.py - The release you picked, remembered per show
================================================================
SmartPlay and automatic playback use it to continue a show with the same release,
also when other shows were watched in between.
"""

import re

from resources.lib.ui import store

_FILE = 'releases.json'
_MAX_SHOWS = 200

_CHECKSUM = re.compile(r'[\[(][0-9A-Fa-f]{8}[\])]')
_EXTENSION = re.compile(r'\.(?:mkv|mp4|avi|m2ts|ts)$', re.I)
_VERSION = re.compile(r'(?<=\d)v\d+\b', re.I)
_GROUP_START = re.compile(r'^\s*[\[【]([^\]】]+)[\]】]')
_GROUP_END = re.compile(r'-([A-Za-z0-9_]{2,}(?:-(?:raws|subs))?)$', re.I)
_TRAILING_NOTES = re.compile(r'(?:\s*[\[(][^\[\]()]*[\])])+$')
_NOT_A_GROUP = {'dl', 'rip', 'ray', 'audio', 'sub', 'subs', 'dub', 'multi', 'hd'}
_BATCH = re.compile(r'\b(?:batch|complete)\b', re.I)
_RANGE = re.compile(r'\d+(?:-|\s*~\s*|\s+to\s+)E?\d+', re.I)  # 01-12, 01 ~ 12, 1 to 12, E01-E12
# Numbers in a title that are no episode number: resolution, bit depth, codec, audio channels, year, season, part
_NOT_EPISODE = re.compile(r'\d{3,4}[pi]\b|\d+-?bits?\b|[hx]\.?26[45]|\b\d\.\d\b|\d+ch\b|\b(?:19|20)\d\d\b'
                          r'|\bS\d+(?=E\d)|\b(?:S|Season\s*)\d+\b|\b\d+(?:st|nd|rd|th)\s+Season\b|\b(?:Part|Cour)\s*\d+\b', re.I)


def _load():
    return store.load(_FILE, {})


def _save(shows):
    store.save(_FILE, shows)


def recall(mal_id):
    return _load().get(str(mal_id))


def remember(mal_id, episode, source, picked=True):
    """*picked*: the user chose this release (Source Select, the SeaDex list); False for an automatic play."""
    shows = _load()
    shows.pop(str(mal_id), None)  # the newest pick goes last, the oldest is dropped first
    shows[str(mal_id)] = {
        'episode': int(episode),
        'hash': _torrent_hash(source),
        'embed': _embed_key(source),
        'title': str(source['release_title']),
        'quality': source.get('quality'),
        'provider': source.get('provider'),
        'single': 'BATCH' not in source.get('info', ()) and _single(str(source['release_title']), episode),
        'picked': bool(picked),
    }
    _save(dict(list(shows.items())[-_MAX_SHOWS:]))


def forget(mal_id):
    shows = _load()
    if shows.pop(str(mal_id), None):
        _save(shows)


def clear():
    store.save(_FILE, {})


def _uncached(source):
    return 'uncached' in source['type']


def _torrent_hash(source):
    info_hash = source.get('hash')
    return info_hash.lower() if source['type'].startswith('torrent') and isinstance(info_hash, str) else ''


def _embed_key(source):
    if source['type'] not in ('embed', 'direct'):
        return ''
    return ' '.join([source['provider'], *map(str, source['info'])])


def _parts(title):
    """Title split into text, number, text, ... without what changes between episodes of one release."""
    title = _EXTENSION.sub('', _CHECKSUM.sub('', title).strip())
    return re.split(r'(\d+)', ' '.join(_VERSION.sub('', title).split()).lower())


def _same_title(picked, title, step):
    """True if the titles only differ by the episode number, which has to move *step* episodes."""
    old, new = _parts(picked), _parts(title)
    if len(old) != len(new) or old[::2] != new[::2]:
        return False
    moved = [int(b) - int(a) for a, b in zip(old[1::2], new[1::2]) if int(a) != int(b)]
    return all(m == step for m in moved)


def _other_episode_of(picked, title, step):
    """True if the title is the picked one with its numbers moved, but not by *step*: another episode."""
    old, new = _parts(picked), _parts(title)
    return len(old) == len(new) and old[::2] == new[::2] and not _same_title(picked, title, step)


def _group(title):
    title = _EXTENSION.sub('', title.strip())
    if found := _GROUP_START.match(title):
        return found[1].strip().lower()
    found = _GROUP_END.search(_TRAILING_NOTES.sub('', title))
    group = found[1].lower() if found else ''
    return '' if group in _NOT_A_GROUP or group.isdigit() else group


def _single(title, episode):
    """True when the title names one episode, this one: not a batch, not a range of episodes."""
    title = _NOT_EPISODE.sub(' ', _CHECKSUM.sub('', title))
    if _BATCH.search(title) or _RANGE.search(title):
        return False
    return any(int(number) == int(episode) for number in re.findall(r'\d+', title))


def _old_episode(picked, source, episode):
    """True for the very file that was picked for another episode, or another file of that episode.

    A search for an episode can also list the torrents of the episodes next to it. Playing the
    picked release again would then play the episode before (Otaku issue #237).
    """
    if picked['hash'] and _torrent_hash(source) == picked['hash']:
        return True
    title = str(source['release_title'])
    return _single(title, picked['episode']) and not _single(title, episode)


def _likeness(picked, title):
    """Share of the words two titles have in common: same codec, source, language, ..."""
    old, new = (set(re.findall(r'\w+', t.lower())) for t in (picked, title))
    return len(old & new) / (len(old | new) or 1)


def find(mal_id, episode, sources):
    """The source to continue the show with, or None if nothing is remembered or it isn't available."""
    if not (picked := recall(mal_id)):
        return None
    if picked['embed']:
        return next((s for s in sources if _embed_key(s) == picked['embed']), None)

    files = [s for s in sources if not _embed_key(s)]
    step = int(episode) - picked['episode']
    single = picked.get('single')
    if single is None:  # remembered before this was stored
        single = _single(picked['title'], picked['episode'])
    if single and step:
        # The pick was one episode's file: it can't be the release of this episode
        files = [s for s in files if not _old_episode(picked, s, episode)]
    ready = [s for s in files if not _uncached(s)]
    for candidates in (ready, [s for s in files if _uncached(s)]):
        # A batch is the same torrent for every episode, single episodes have the same title pattern
        for source in candidates:
            if picked['hash'] and _torrent_hash(source) == picked['hash']:
                return source
        for source in candidates:
            if _same_title(picked['title'], str(source['release_title']), step):
                return source
        # Titles with the episode's name in them, or a batch instead of single episodes
        if group := _group(picked['title']) if candidates is ready else '':
            same_group = [s for s in candidates if _group(str(s['release_title'])) == group and s.get('quality') == picked['quality']
                          and not _other_episode_of(picked['title'], str(s['release_title']), step)]
            if same_group:
                return max(same_group, key=lambda s: _likeness(picked['title'], str(s['release_title'])))
    return None
