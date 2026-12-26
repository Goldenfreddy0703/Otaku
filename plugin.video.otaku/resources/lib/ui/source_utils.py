"""source_utils.py - Source Quality & Filtering Engine
=====================================================
Detects video quality, codec, audio format, and subtitle info from
release titles.  Provides regex-based torrent filtering, fuzzy matching,
and file-selection helpers used by the resolver pipeline.

Sections
--------
Quality & Info Detection   - getQuality, getAudio_lang, getInfo, etc.
Episode Regex              - get_cache_check_reg, convert_to_bytes, get_size
Release Title Matching     - match_release_titles (cloud / local files)
Fuzzy Matching             - get_fuzzy_match, get_best_match
Torrent Filtering          - filter_sources (season / episode / part regex)
Text Cleaning              - remove_patterns, cleanup_text, clean_text, cleanTitle
File Utilities             - is_file_ext_valid, video_ext, user_select, get_embedhost
Chapter Keywords           - CHAPTER_*_KEYWORDS, chapter_title_matches_intro/outro
Filter UI vocabulary       - INFO_STRUCT (codec / HDR / audio / misc tags for filter dialog)
"""

import re
import string
import unicodedata
import xbmc


from resources.lib.ui import control

res = ['EQ', '480p', '720p', '1080p', '4k']

UNVERIFIED_TAG = 'UNVERIFIED-SEASON'

# Queried by ID for one exact episode, so their results already belong to the right season
_ID_BASED_PROVIDERS = {'torrentio'}

# Filter dialog: selectable tags per category (see windows/filter_select.py)
INFO_STRUCT = {
    "videocodec": {
        "AVC", "HEVC", "XVID", "DIVX", "WMV", "MP4", "MPEG", "VP9", "AV1",
    },
    "hdrcodec": {
        "DV", "HDR", "HYBRID", "SDR",
    },
    "audiocodec": {
        "AAC", "DTS", "DTS-HDMA", "DTS-HDHR", "DTS-X", "ATMOS", "TRUEHD",
        "DD+", "DD", "MP3", "WMA", "OPUS",
    },
    "audiochannels": {
        "2.0", "5.1", "7.1",
    },
    "misc": {
        "CAM", "HDTV", "PDTV", "REMUX", "HDRIP", "BLURAY", "DVDRIP", "WEB",
        "HC", "SCR", "3D", "60-FPS", "BATCH"
    },
}


# ═══════════════════════════════════════════════════════════════════════════
#  MKV / container chapter title keywords (ffprobe, optional skip hints)
# ═══════════════════════════════════════════════════════════════════════════
# Substrings are matched case-insensitively. Entries in the *_SHORT_* frozensets
# use word boundaries (\b) to cut false positives (e.g. "op" in "operation").
# Naming varies wildly by muxer; treat matches as hints only — combine with
# time sanity checks and never override AniSkip / AnimeSkip when present.

_CHAPTER_SHORT_INTRO = frozenset({'op', 'op1', 'op2', 'ncop'})
_CHAPTER_SHORT_OUTRO = frozenset({'ed', 'ed1', 'ed2', 'ed3', 'nced', 'pv'})

# Longer phrases first (checked in order for documentation; matching uses any()).
CHAPTER_INTRO_KEYWORDS = (
    'opening theme',
    'opening sequence',
    'opening animation',
    'opening song',
    'opening credit',
    'opening credits',
    'openning',  # common typo
    'title sequence',
    'title animation',
    'title song',
    'main title',
    'tv opening',
    'tv size op',
    'tv-size op',
    'opening',
    'intro',
    'prologue',  # sometimes used for cold open; gate with duration if used
    '序章',
    'オープニング',
    'オープニングテーマ',
    '前クレジット',
    'nc op',
)

CHAPTER_OUTRO_KEYWORDS = (
    'ending theme',
    'ending sequence',
    'ending animation',
    'ending song',
    'ending credit',
    'ending credits',
    'end credits',
    'end credit',
    'credit roll',
    'credit sequence',
    'closing theme',
    'closing credits',
    'closing animation',
    'main ending',
    'tv ending',
    'tv size ed',
    'tv-size ed',
    'ending',
    'credits',
    'outro',
    'epilogue',
    'post-credits',
    'post credits',
    'after credits',
    'next episode',
    'next time',
    'next on',
    'web preview',
    'episode preview',
    'preview',
    '予告',
    '次回予告',
    'エンディング',
    'エンディングテーマ',
    'ノンクレジット',
    'nc ed',
)


def chapter_title_matches_intro(title):
    """
    Return True if title looks like an opening / OP chapter (substring / word match).
    """
    return _chapter_title_matches_bucket(title, CHAPTER_INTRO_KEYWORDS, _CHAPTER_SHORT_INTRO)


def chapter_title_matches_outro(title):
    """
    Return True if title looks like an ending / ED / credits / preview chapter.
    """
    return _chapter_title_matches_bucket(title, CHAPTER_OUTRO_KEYWORDS, _CHAPTER_SHORT_OUTRO)


def _chapter_title_matches_bucket(title, phrases, short_tokens):
    t = (title or '').strip().lower()
    if not t:
        return False
    for phrase in phrases:
        if phrase in t:
            return True
    for tok in short_tokens:
        if re.search(r'\b' + re.escape(tok) + r'\b', t):
            return True
    return False


# ═══════════════════════════════════════════════════════════════════════════
#  Quality & Info Detection
# ═══════════════════════════════════════════════════════════════════════════

def getAudio_lang(release_title):
    release_title = cleanTitle(release_title)
    if any(i in release_title for i in ['multi audio', 'multi lang', 'multiple audio', 'multiple lang']):
        lang = 0
    elif any(i in release_title for i in ['dual audio']):
        lang = 1
    elif any(i in release_title for i in ['dub', 'dubbed']):
        lang = 3
    else:
        lang = 2
    return lang


def getAudio_channel(release_title):
    release_title = cleanTitle(release_title)
    if any(i in release_title for i in ['2 0 ', '2 0ch', '2ch']):
        channel = 0
    elif any(i in release_title for i in ['5 1 ', '5 1ch', '6ch']):
        channel = 1
    elif any(i in release_title for i in ['7 1 ', '7 1ch', '8ch']):
        channel = 2
    else:
        channel = 3
    return channel


def getSubtitle_lang(release_title):
    release_title = cleanTitle(release_title)
    if any(i in release_title for i in ['multi sub', 'multiple sub']):
        sub = 0
    else:
        sub = 1
    return sub


def getQuality(release_title):
    release_title = release_title.lower()
    if any(i in release_title for i in ['4k', '2160', "216o"]):
        quality = 4
    elif any(i in release_title for i in ["1080", "1o80", "108o", "1o8o"]):
        quality = 3
    elif any(i in release_title for i in ["720", "72o"]):
        quality = 2
    else:
        quality = 1
    return quality


# Tag-detection table: (label, [keywords...])
# Checked in order — first match per label wins.
_INFO_TAGS = (
    # ── Video Codec ──
    ('AVC',         ['x264', 'x 264', 'h264', 'h 264', 'avc']),
    ('HEVC',        ['x265', 'x 265', 'h265', 'h 265', 'hevc']),
    ('XVID',        ['xvid']),
    ('DIVX',        ['divx']),
    ('MP4',         ['mp4']),
    ('WMV',         ['wmv']),
    ('MPEG',        ['mpeg']),
    ('VP9',         ['vp9']),
    ('AV1',         ['av1']),
    ('REMUX',       ['remux', 'bdremux']),
    ('HDR',         [' hdr ', 'hdr10', 'hdr 10', 'uhd bluray 2160p', 'uhd blu ray 2160p',
                     '2160p uhd bluray', '2160p uhd blu ray', '2160p bluray hevc truehd',
                     '2160p bluray hevc dts', '2160p bluray hevc lpcm',
                     '2160p us bluray hevc truehd', '2160p us bluray hevc dts']),
    ('SDR',         [' sdr ']),
    ('DV',          [' dv ', 'dovi', 'dolby vision', 'dolbyvision']),
    # ── Audio Codec ──
    ('AAC',         ['aac']),
    ('DTS',         ['dts']),
    ('DTS-HDMA',    ['hd ma', 'hdma']),
    ('DTS-HDHR',    ['hd hr', 'hdhr', 'dts hr', 'dtshr']),
    ('DTS-X',       ['dtsx', ' dts x']),
    ('ATMOS',       ['atmos']),
    ('TRUEHD',      ['truehd', 'true hd']),
    ('DD+',         ['ddp', 'dd+', 'eac3', ' e ac3', ' e ac 3']),
    ('DD',          [' dd ', 'dd2', 'dd5', 'dd7', ' ac3', ' ac 3']),
    ('MP3',         ['mp3']),
    ('WMA',         [' wma']),
    ('OPUS',        ['opus']),
    ('DUB',         ['dub', 'dubbed']),
    ('DUAL-AUDIO',  ['dual audio']),
    ('MULTI-AUDIO', ['multi audio', 'multi lang', 'multiple audio', 'multiple lang']),
    # ── Channels ──
    ('2.0',         ['2 0 ', '2 0ch', '2ch']),
    ('5.1',         ['5 1 ', '5 1ch', '6ch']),
    ('7.1',         ['7 1 ', '7 1ch', '8ch']),
    # ── Subtitles ──
    ('MULTI-SUB',   ['multi sub', 'multiple sub']),
    # ── Source ──
    ('BLURAY',      ['bluray', 'blu ray', 'bdrip', 'bd rip', 'brrip', 'br rip']),
    ('WEB',         [' web ', 'webrip', 'webdl', 'web rip', 'web dl']),
    ('HDRIP',       [' hdrip', ' hd rip']),
    ('DVDRIP',      ['dvdrip', 'dvd rip']),
    ('HDTV',        ['hdtv']),
    ('PDTV',        ['pdtv']),
    ('CAM',         [' cam ', 'camrip', 'hdcam', 'hd cam', ' ts ', 'hd ts', 'hdts',
                     'telesync', ' tc ', 'hd tc', 'hdtc', 'telecine', 'xbet']),
    ('SCR',         ['dvdscr', ' scr ', 'screener']),
    ('HC',          ['korsub', ' kor ', ' hc']),
    ('BLUR',        ['blurred']),
    ('3D',          [' 3d', ' half ou', ' half sbs']),
    ('60-FPS',      [' 60 fps', ' 60fps']),
    # ── Batch ──
    ('BATCH',       ['batch', 'complete series']),
)


def getInfo(release_title):
    release_title = cleanTitle(release_title)
    return [label for label, keywords in _INFO_TAGS
            if any(kw in release_title for kw in keywords)]


# ═══════════════════════════════════════════════════════════════════════════
#  Episode Regex & Size Helpers
# ═══════════════════════════════════════════════════════════════════════════

def get_cache_check_reg(episode):
    episode = str(episode)
    season = ''
    reg_string = r'''(?ix)                              # Ignore case (i), and use verbose regex (x)
                 (?:                                    # non-grouping pattern
                   s|season                             # s or season
                   )?
                 ({})?                                  # season num format
                 (?:                                    # non-grouping pattern
                   e|x|episode|ep|ep\.|_|-|\(           # e or x or episode or start of a line
                   )                                    # end non-grouping pattern
                 \s*                                    # 0-or-more whitespaces
                 (?<![\d])
                 ({}|{}|{})                             # episode num format: xx or xxx or xxxx
                 (?![\d])
                 '''.format(season, episode.zfill(2), episode.zfill(3), episode.zfill(4))
    return re.compile(reg_string)


def convert_to_bytes(size, units):
    unit = units.upper()
    if unit == 'KB':
        byte_size = size * 2**10
    elif unit == 'MB':
        byte_size = size * 2**20
    elif unit == 'GB':
        byte_size = size * 2**30
    elif unit == 'TB':
        byte_size = size * 2**40
    else:
        raise ValueError("Unit must be 'KB', 'MB', 'GB', 'TB' ")
    return byte_size


def get_size(size=0):
    power = 1024.0
    n = 0
    power_labels = {0: 'B', 1: 'KB', 2: 'MB', 3: 'GB'}
    while size > power:
        size /= power
        n += 1
    return '{0:.2f} {1}'.format(size, power_labels[n])


# ═══════════════════════════════════════════════════════════════════════════
#  Release Title Matching
# ═══════════════════════════════════════════════════════════════════════════

# Where the show name stops in a release: a season, episode or quality tag
_NAME_END_RE = re.compile(r"""(?ix)
    (?P<dash>\s-\s*(?:ep?\s*)?\d+(?:v\d)?(?![a-z0-9]))           # - 12
    | (?<![a-z0-9])(?:
        s\d{1,2}(?:[\s._-]*[ep]\d+)? | seasons?(?=[\s._-]*\d) | all\s+seasons | \d{1,2}(?:st|nd|rd|th)[\s._-]+season
        | ep?[\s._]?\d+ | episodes? | v\d | vol
        | \d{3,4}[pi] | [248]k | u?hd | hdtv | bd(?:rip|remux)? | blu[\s-]?ray | dvd(?:rip)? | web(?:[\s-]?(?:rip|dl))? | remux
        | [hx][\s.]?26[45] | hevc | avc | av1 | aac | flac | 10[\s-]?bits?
    )(?![a-z0-9])
""")
_RELEASE_SEASON_RE = re.compile(r'(?i)(?<![a-z0-9])(?:s|season[\s._-]*)\d{1,2}(?!\d)|(?<!\d)\d{1,2}(?:st|nd|rd|th)[\s._-]+season')
_NAME_NOISE = {
    'tv', 'animation', 'anime', 'series', 'complete', 'completed', 'full', 'collection', 'batch', 'end', 'uncensored', 'uncut', 'remastered',
    'multi', 'dual', 'audio', 'sub', 'subs', 'subbed', 'dub', 'dubbed', 'english', 'eng', 'weekly', 'mkv', 'mp4', 'avi',
}


def _title_words(text):
    text = re.sub(r"['\u2018\u2019`]", '', text.replace('×', ' x ').replace('&', ' and '))
    has_letters = any(char.isalpha() for char in text)
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode('ascii')
    words = [w.lstrip('0') or '0' if w.isdigit() else w for w in re.findall(r'[a-z0-9]+', text.lower())]
    # Only the number is left of a name in another script
    return [] if has_letters and all(w.isdigit() for w in words) else words


def _name_words(words):
    return [w for w in words if w not in _NAME_NOISE] or words


def match_release_titles(titles, filenames, season=None):
    """
    Indices of the releases named after one of a show's titles, best matches first.

    A release matches when its name is made of the title's words, with none missing and none
    extra: a word the titles don't have means another show, arc or sequel number. Spacing,
    punctuation, word order and small spelling differences don't matter ("Aoashi" = "Ao Ashi").

    Releases often drop part of a long title, so for a title such as "Show: Arc Name":
      - the last part plus any other part is enough ("Demon Slayer Mugen Train")
      - when season is 2 or later, one part or the first words are enough for a release that
        names its season ("Demon Slayer S03E05"), as filter_sources has checked the number.
        In season 1 that would confuse a spin-off with its main show
    """
    from difflib import get_close_matches
    from resources.lib.ui import utils

    vocabulary = set()
    full, parts, single = [], [], []
    for title in titles:
        title = re.sub(r'\((?:TV|\d{4})\)', '', title or '')
        vocabulary.update(_title_words(title))
        title = utils.strip_season_tokens(title, parts=True)
        words = _name_words(_title_words(title))
        if not words:
            continue
        full.append(words)
        segments = [_name_words(w) for w in map(_title_words, re.split(r':\s|\s[-~\u2013]|[~\u2013]', title)) if w]
        if len(segments) > 1:
            parts.append(segments)
            single += [s for s in segments if len(''.join(s)) >= 4]
        single += [words[:n] for n in range(1, len(words)) if n > 1 or len(words[0]) >= 6]

    season = int(season or 0)
    if season > 1:
        # "Overlord Season 2" is also released as "Overlord 2" and "Overlord II"
        vocabulary.update([str(season)] + [roman.lower() for roman, n in utils.ROMAN_SEASONS.items() if n == season])
    known = {}

    def to_known(word):
        """The title word this one spells, or None."""
        if word not in known:
            close = [word] if word in vocabulary else []
            if not close and len(word) >= 5 and word.isalpha():
                close = get_close_matches(word, vocabulary, 1, 0.88)
            known[word] = close[0] if close else None
        return known[word]

    def same(name, joined, words):
        return joined == ''.join(words) or name == set(words)

    def score(filename):
        later_season = season > 1 and _RELEASE_SEASON_RE.search(filename)
        best = 0
        # Releases often add the title in another language: "Aoashi S02E03 | Ao Ashi Season 2"
        for chunk in re.split(r'[\[\](){}|\u3010\u3011]|\s/\s', filename):
            tag = _NAME_END_RE.search(chunk)
            words = _title_words(chunk[:tag.start()] if tag else chunk)
            # Another number is the year or episode, unless a title has it ("Mob Psycho 100").
            # Before " - 12" it is a sequel number instead ("Spy x Family 3 - 04")
            sequel = tag and tag.group('dash')
            end = next((i for i, w in enumerate(words)
                        if i and w.isdigit() and w not in vocabulary and not (sequel and len(w) < 4)), len(words))
            words = [w for w in words[:end] if w not in _NAME_NOISE]
            if not words:
                continue
            joined = ''.join(words)
            name = {to_known(w) for w in words}
            if any(same(name, joined, w) for w in full):
                return 3
            if None not in name:
                if any(name >= set(w) for w in full):
                    return 3
                if any(name >= set(p[-1]) and any(name >= set(s) for s in p[:-1]) for p in parts):
                    best = 2
            if later_season and any(joined == ''.join(w) or None not in name and name >= set(w) for w in single):
                best = max(best, 1)
        return best

    scores = [(score(filename), i) for i, filename in enumerate(filenames)]
    matches = [i for s, i in sorted(scores, key=lambda x: -x[0]) if s]
    control.log(f"Title Match: {len(matches)}/{len(filenames)} releases match {titles}")
    return matches


# ═══════════════════════════════════════════════════════════════════════════
#  Fuzzy Matching
# ═══════════════════════════════════════════════════════════════════════════

def get_fuzzy_match(query, filenames):
    """
    Multi-stage fuzzy matching for torrent/file selection.
    Uses local algorithms for accuracy and speed (no external API dependency).

    Returns: List of indices that match the query, sorted by best match first
    """
    from difflib import SequenceMatcher

    if not query or not filenames:
        return []

    # Normalize query for matching
    query_clean = cleanTitle(query)
    query_lower = query.lower()

    # Stage 1: Exact match (case-insensitive)
    exact_matches = []
    for i, filename in enumerate(filenames):
        if query_lower in filename.lower():
            exact_matches.append((i, 1.0))  # Perfect score

    if exact_matches:
        control.log(f"Fuzzy Match: Found {len(exact_matches)} exact matches for '{query}'")
        return [i for i, _ in exact_matches]

    # Stage 2: Token-based matching (handles reordered words)
    query_tokens = set(query_clean.split())
    token_matches = []

    for i, filename in enumerate(filenames):
        filename_clean = cleanTitle(filename)
        filename_tokens = set(filename_clean.split())

        # Calculate token overlap
        common_tokens = query_tokens & filename_tokens
        if common_tokens:
            # Jaccard similarity: intersection / union
            jaccard = len(common_tokens) / len(query_tokens | filename_tokens)

            # Token coverage: what % of query tokens are present
            coverage = len(common_tokens) / len(query_tokens) if query_tokens else 0

            # Combined score (weighted average)
            score = (jaccard * 0.4) + (coverage * 0.6)

            if score >= 0.5:  # Threshold: at least 50% match
                token_matches.append((i, score))

    if token_matches:
        token_matches.sort(key=lambda x: x[1], reverse=True)
        control.log(f"Fuzzy Match: Found {len(token_matches)} token matches for '{query}' (best: {token_matches[0][1]:.2f})")
        return [i for i, _ in token_matches]

    # Stage 3: Sequence matching with difflib (handles typos, partial matches)
    sequence_matches = []
    threshold = control.getInt('general.fuzzy') / 100.0 if control.getInt('general.fuzzy') > 0 else 0.6

    for i, filename in enumerate(filenames):
        filename_clean = cleanTitle(filename)

        # Use SequenceMatcher for similarity ratio
        ratio = SequenceMatcher(None, query_clean, filename_clean).ratio()

        if ratio >= threshold:
            sequence_matches.append((i, ratio))

    if sequence_matches:
        sequence_matches.sort(key=lambda x: x[1], reverse=True)
        control.log(f"Fuzzy Match: Found {len(sequence_matches)} sequence matches for '{query}' (best: {sequence_matches[0][1]:.2f})")
        return [i for i, _ in sequence_matches]

    # Stage 4: Fallback - Close matches with lower threshold
    fallback_matches = []

    for i, filename in enumerate(filenames):
        filename_clean = cleanTitle(filename)

        # Try both ways (query in filename, filename in query)
        ratio1 = SequenceMatcher(None, query_clean, filename_clean).ratio()
        ratio2 = SequenceMatcher(None, query_lower, filename.lower()).ratio()

        max_ratio = max(ratio1, ratio2)

        if max_ratio >= 0.4:  # Lower threshold for fallback
            fallback_matches.append((i, max_ratio))

    if fallback_matches:
        fallback_matches.sort(key=lambda x: x[1], reverse=True)
        control.log(f"Fuzzy Match: Found {len(fallback_matches)} fallback matches for '{query}' (best: {fallback_matches[0][1]:.2f})")
        return [i for i, _ in fallback_matches[:10]]  # Limit to top 10

    # No matches found
    control.log(f"Fuzzy Match: No matches found for '{query}'")
    return []


# Set by the resolver: whether the user picked the source being resolved (Source Select), not autoplay
user_picked = False


def get_best_match(dict_key, dictionary_list, episode, pack_select=False, filename=None):
    control.setBool('best_match', True)
    regex = get_cache_check_reg(episode)
    files = []
    for i in dictionary_list:
        path = re.sub(r'\[.*?]', '', i[dict_key].split('/')[-1])
        if not is_file_ext_valid(path):
            continue
        if filename and not pack_select and filename in i.get(dict_key, ''):
            return i
        i['regex_matches'] = regex.findall(path)
        files.append(i)
    if pack_select:
        files = user_select(files, dict_key)
    else:
        videos = files
        files = [i for i in videos if len(i['regex_matches']) > 0]
        if len(files) == 0 and len(videos) == 1 and user_picked:
            # A source the user picked with a single video: that video must be the one they want, even
            # without an episode number in its name (e.g. all episodes of an OVA in one file). Not for
            # autoplay, where such a file can be something else (a compilation movie in the cloud).
            return videos[0]
        if len(files) == 0:
            control.setBool('best_match', False)
            return {}
        files = sorted(files, key=lambda x: len(' '.join(list(x['regex_matches'][0]))), reverse=True)
        if len(files) != 1:
            files = user_select(files, dict_key)

    return files[0]


# ═══════════════════════════════════════════════════════════════════════════
#  Torrent Filtering
# ═══════════════════════════════════════════════════════════════════════════

def filter_kwargs(hints):
    """filter_sources keyword arguments from a scrape's hints."""
    hints = hints or {}
    return {'season_source': hints.get('season_source'), 'absolute_episode': hints.get('absolute_episode'), 'alt_season': hints.get('alt_season')}


def normalize_keyword_text(value):
    """Lowercase with punctuation and spaces removed, so 'Erai-raws' matches 'erairaws'."""
    return re.sub(r'[\W_]+', '', str(value or '').lower())


def parse_keywords(text):
    """Split a comma-separated keyword setting into normalized, non-empty keywords."""
    return [k for k in (normalize_keyword_text(k) for k in (text or '').split(',')) if k]


def filter_release_titles(sources, include, exclude, match_all):
    """Keep sources whose release title has the include keywords and none of the exclude keywords.

    include and exclude come from parse_keywords (normalized).

    match_all: every include keyword must be present (AND), otherwise at least one (OR).
    """
    kept = []
    for source in sources:
        title = normalize_keyword_text(source.get('release_title'))
        if include:
            matches = [k in title for k in include]
            if not (all(matches) if match_all else any(matches)):
                continue
        if any(k in title for k in exclude):
            continue
        kept.append(source)
    return kept


def get_release_info(res):
    """getInfo for a scraped release, flagging a season the filter could not confirm."""
    info = getInfo(res['name'])
    if res.get('relaxed'):
        info.append(UNVERIFIED_TAG)
    return info


def filter_sources(provider, torrent_list, mal_id, season=None, episode=None, part=None, anidb_id=True, season_source=None, absolute_episode=None, alt_season=None):
    from resources.lib.ui import database
    """
    Filter torrents based on season, episode, and part information.
    Uses improved regex patterns to handle a wider variety of media title formats.

    season_source says how the season was found (see utils.resolve_season). A 'default'
    season never rejects a release, and a 'title' season is dropped from the check when
    it would otherwise reject everything. absolute_episode also counts as a match for
    groups that number later seasons continuously. alt_season is the season the titles
    name when TVDB maps the show elsewhere, and is accepted next to season.
    """
    # Check for Large Animes or Tvdb Animes with season 0
    if season == 1:
        mal_mapping = database.get_mappings(mal_id, 'mal_id')
        if mal_mapping and 'thetvdb_season' in mal_mapping:
            thetvdb_season = mal_mapping['thetvdb_season']
            if thetvdb_season == 'a' or thetvdb_season == 0:
                season = None

    check_season = provider not in _ID_BASED_PROVIDERS and season_source != 'default'
    stats = {'season': 0, 'episode': 0, 'part': 0}
    filtered = _filter_pass(provider, torrent_list, season, episode, part, absolute_episode, check_season, stats, alt_season)

    if not filtered and torrent_list and check_season and season_source == 'title':
        filtered = _filter_pass(provider, torrent_list, season, episode, part, absolute_episode, False, {'season': 0, 'episode': 0, 'part': 0}, alt_season)
        for torrent in filtered:
            torrent['relaxed'] = True

    control.log(
        f"Filter {provider}: kept {len(filtered)}/{len(torrent_list)} "
        f"(dropped season={stats['season']} episode={stats['episode']} part={stats['part']}) "
        f"season={season} alt={alt_season} source={season_source} episode={episode} absolute={absolute_episode}")
    return filtered


def _filter_pass(provider, torrent_list, season, episode, part, absolute_episode, check_season, stats, alt_season):
    # Define regexes from the testing file
    regex_season = re.compile(r"(?i)\b(?:s(?:eason)?[ ._-]?(\d{1,2}))(?!\d)")
    regex_ordinal_season = re.compile(r"(?i)\b(\d{1,2})(?:st|nd|rd|th)[ ._-]+season\b")
    regex_season_pack = re.compile(r"(?i)\b(?:seasons?[ ._-]?\d{1,2}[~-]\d{1,2}|s\d{1,2}\s*[~-]\s*s\d{1,2})(?!\d)")
    regex_episode = re.compile(r"""(?ix)
        (?:^|[\s._-])                     # separator
        (?:e(?:p)?\s?(\d{1,4}))           # E12, EP12
        |
        -\s?(\d{1,4})\b                   # - 12
        |
        \b(?:episode|ep|e)\s?(\d{1,4})\b   # ep 03
        |
        s\d{1,2}e(\d{1,4})                # s01e07 format
        |
        (\d{1,4})\s+(\d{1,4})             # standalone episode range
    """)
    regex_episode_range = re.compile(r"(\d{1,4})\s*[~\-]\s*(\d{1,4})")
    regex_part = re.compile(r"(?i)\b(?:part|cour)[ ._-]?(\d+)(?:[&-](\d+))?\b")
    regex_trailing_number = re.compile(r"""(?ix)
        \b(?:[a-z]{3,})\s+(\d{1,3})\b
    """)
    regex_ordinal_check = re.compile(r"\b\d+(?:st|nd|rd|th)\b", re.IGNORECASE)

    filtered = []

    # Loop over each torrent in the list
    for torrent in torrent_list:
        # Set up the torrent hash as in the original function
        if provider == 'animetosho':
            if 'hash' not in torrent:
                continue
        elif provider in ('nekobt', 'seadex', 'tsukihime'):
            if 'hash' not in torrent:
                continue
        elif provider == 'nyaa':
            torrent['hash'] = re.findall(r'btih:(.*?)(?:&|$)', torrent['magnet'])[0]
        elif provider == 'realdebrid':
            torrent['hash'] = torrent.get('hash', '')
        elif provider == 'alldebrid':
            torrent['hash'] = torrent.get('hash', '')
        elif provider == 'premiumize':
            torrent['hash'] = torrent.get('id', '')
        elif provider == 'torbox':
            torrent['hash'] = torrent.get('hash', '')
        elif provider == 'torrentio':
            if 'hash' not in torrent:
                continue
        elif provider == 'local':
            torrent['hash'] = torrent.get('path', '')
        elif provider == 'easynews':
            if 'hash' not in torrent or 'name' not in torrent:
                continue
        else:
            continue

        # Select the title based on provider
        if provider in ['realdebrid', 'alldebrid']:
            title = torrent['filename'].lower()
        else:
            title = torrent['name'].lower()

        # Clean the title for extraction
        clean_title = clean_text(title)

        # Extract parts
        part_matches = regex_part.findall(title)
        extracted_parts = []
        for match in part_matches:
            for group in match:
                if group:
                    extracted_parts.append(group)

        # Extract seasons
        season_matches = regex_season.findall(title) + regex_ordinal_season.findall(title)
        extracted_seasons = None
        if season_matches:
            extracted_seasons = ", ".join(season_matches)

        # For episode extraction, remove part tokens from the clean title
        clean_title_no_parts = re.sub(regex_part, "", clean_title)

        # Extract episode using the improved logic from testing.py
        extracted_episode = None

        # First, if an sXXeYY pattern exists, extract the episode number directly
        se_match = re.search(r"s\d{1,2}e(\d{1,4})", clean_title_no_parts, re.IGNORECASE)
        if se_match:
            epnum = se_match.group(1)
            if not (extracted_parts and epnum in extracted_parts):
                extracted_episode = epnum

        # A season token next to a dash would read as an episode range: "s2 - 05" is not 2-5
        clean_title_no_parts = regex_season_pack.sub(" ", clean_title_no_parts)
        clean_title_no_parts = regex_ordinal_season.sub(" ", regex_season.sub(" ", clean_title_no_parts))

        # Otherwise, check for a dedicated episode range using "~" or "-"
        if not extracted_episode:
            range_match = regex_episode_range.search(clean_title_no_parts)
            if range_match:
                start, end = range_match.group(1), range_match.group(2)
                if int(start) <= int(end) and not (extracted_parts and (start in extracted_parts or end in extracted_parts)):
                    extracted_episode = f"{start}-{end}"

        # Fallback: use the regex_episode findall approach
        if not extracted_episode:
            ep_match = regex_episode.findall(clean_title_no_parts)
            if ep_match:
                episodes = []
                for match in ep_match:
                    for group in match:
                        if group and group not in extracted_parts:
                            episodes.append(group)

                if len(episodes) >= 2 and episodes[0].isdigit() and episodes[-1].isdigit():
                    extracted_episode = f"{episodes[0]}-{episodes[-1]}"
                elif episodes:
                    extracted_episode = ", ".join(episodes)

        # Fallback: get final word-number match (unless it matches a part)
        if not extracted_episode:
            trail_matches = regex_trailing_number.findall(clean_title_no_parts)
            if trail_matches:
                last_num = trail_matches[-1]
                if not (extracted_parts and last_num in extracted_parts):
                    if extracted_seasons:
                        try:
                            season_nums = [int(s.strip()) for s in extracted_seasons.split(",") if s.strip().isdigit()]
                            if last_num.isdigit() and int(last_num) in season_nums:
                                extracted_episode = None
                            elif not regex_ordinal_check.search(clean_title_no_parts):
                                extracted_episode = last_num
                        except Exception:
                            season_nums = []
                    elif not regex_ordinal_check.search(clean_title_no_parts):
                        extracted_episode = last_num

        # Determine if we have any metadata to filter by
        has_info = bool(extracted_episode or extracted_seasons or extracted_parts)

        # For the inverted filter, torrents with no info are immediately added.
        if not has_info:
            filtered.append(torrent)
            continue

        valid = True
        absolute_match = False

        # Check episode match if applicable
        if episode and extracted_episode:
            episode_nums = []
            # Handle episode ranges
            if "-" in extracted_episode:
                start, end = extracted_episode.split("-")
                try:
                    episode_nums = list(range(int(start), int(end) + 1))
                except (ValueError, TypeError):
                    valid = False
            # Handle single episode
            else:
                try:
                    episode_nums = [int(extracted_episode)]
                except (ValueError, TypeError):
                    valid = False

            if episode_nums:
                try:
                    req_ep = int(episode)
                    if req_ep not in episode_nums:
                        if absolute_episode in episode_nums:
                            absolute_match = True
                        else:
                            valid = False
                            stats['episode'] += 1
                except (ValueError, TypeError):
                    valid = False

        # Check season match if applicable
        if check_season and season and extracted_seasons and not absolute_match:
            season_nums = []
            for s in extracted_seasons.split(","):
                try:
                    season_nums.append(int(s.strip()))
                except (ValueError, TypeError):
                    pass

            if season_nums:
                try:
                    req_season = int(season)
                    if req_season not in season_nums and alt_season not in season_nums:
                        valid = False
                        stats['season'] += 1
                except (ValueError, TypeError):
                    valid = False

        # Check part match if applicable
        if part and extracted_parts:
            part_nums = []
            for p in extracted_parts:
                try:
                    part_nums.append(int(p))
                except (ValueError, TypeError):
                    pass

            if part_nums:
                try:
                    req_part = int(part)
                    if req_part not in part_nums:
                        valid = False
                        stats['part'] += 1
                except (ValueError, TypeError):
                    valid = False

        if valid:
            filtered.append(torrent)

    return filtered


# ═══════════════════════════════════════════════════════════════════════════
#  Text Cleaning
# ═══════════════════════════════════════════════════════════════════════════

def remove_patterns(text):
    patterns = [
        r"\b(?:360p|480p|720p|1080p|2160p|4k)(?!\d)",
        r"\b10\s?bits?\b",  # matches 10bit, 10bits, 10 bit, 10 bits
        r"\b(?:h\.?\s?264|x\.?\s?264|h\.?\s?265|x\.?\s?265|hevc|avc|hls)(?!\d)",
        r"\b(?:web-dl|webrip|bluray|hdrip|dvdrip|hdtv|pdtv|cam|screener)\b",
        r"\b(?:hdr10|hdr|sdr|dv|dolby vision|dovi)\b",
        r"\b(?:mp4|vp9|av1|mpeg|xvid|divx|wmv|flac)\b",
        r"\b(?:aac|mp3|opus|ddp|dd(?:\s?(?:2|5|7))|ac3|dts(?:-hdma|-hdhr|-x)?|atmos|truehd)(?:\d+(?:\.\d+)?)?\b",
        r"\b(?:1\.0|2\.0|5\.1|7\.1|2ch|5ch|7ch|8ch)\b",
        r"\b(?:3d|60[-\s]?fps)\b",
        r"\b(?:multi audio|dual audio|dub(?:bed)?|multi sub|batch|complete series)\b"
    ]
    combined_pattern = "|".join(patterns)
    return re.sub(combined_pattern, "", text, flags=re.I)


def cleanup_text(text):
    # Remove content within brackets or parentheses
    text = re.sub(r"\[.*?\]|\(.*?\)", "", text).strip()
    # Replace special characters with a space, but preserve dashes for episode range detection
    text = re.sub(r"[:/,!?()'\"\\\[\]_.]", " ", text)
    # Collapse multiple spaces into one
    return re.sub(r"\s+", " ", text).strip()


def clean_text(text):
    text = remove_patterns(text)
    text = cleanup_text(text)
    return text


def cleanTitle(title):
    title = title.lower()
    result = ''.join(char for char in title if char in string.printable)
    title = result.encode('ascii', errors='ignore').decode('ascii', errors='ignore')
    apostrophe_replacement = 's'
    title = title.replace("\\'s", apostrophe_replacement)
    title = title.replace("'s", apostrophe_replacement)
    title = title.replace("&#039;s", apostrophe_replacement)
    title = title.replace(" 039 s", apostrophe_replacement)
    title = re.sub(r'[:/,!?()\'"\\\[\]\-_.]', ' ', title)
    title = re.sub(r'\s+', ' ', title)
    title = re.sub(r'&', 'and', title)
    return title.strip()


# ═══════════════════════════════════════════════════════════════════════════
#  File Utilities
# ═══════════════════════════════════════════════════════════════════════════

def is_file_ext_valid(file_name):
    return False if '.' + file_name.split('.')[-1] not in video_ext() else True


def video_ext():
    COMMON_VIDEO_EXTENSIONS = xbmc.getSupportedMedia('video').split('|')
    COMMON_VIDEO_EXTENSIONS = [i for i in COMMON_VIDEO_EXTENSIONS if i != '' and i != '.zip']
    return COMMON_VIDEO_EXTENSIONS


def user_select(files, dict_key):
    idx = control.select_dialog('Select File', [i[dict_key].rsplit('/')[-1] for i in files])
    if idx == -1:
        file = [{'path': ''}]
    else:
        file = [files[idx]]
    return file


def get_embedhost(url):
    s = re.search(r'(?://|\.)([^.]+)\.', url)
    return s.group(1)
