import json
import pickle
import re
import urllib.parse

from bs4 import BeautifulSoup
from resources.lib.ui import control, database, source_utils
from resources.lib.ui.BrowserBase import BrowserBase


class Sources(BrowserBase):
    _BASE_URL = 'https://www.animeworld.ac/'

    def get_sources(self, mal_id, episode):
        show = database.get_show(mal_id)
        if not show:
            control.log(f"AnimeWorld: No show found for MAL ID {mal_id}", level='info')
            return []

        kodi_meta_raw = show.get('kodi_meta')
        if not kodi_meta_raw:
            control.log(f"AnimeWorld: Missing kodi_meta for MAL ID {mal_id}", level='info')
            return []
        kodi_meta = pickle.loads(kodi_meta_raw)
        title = self._clean_title(kodi_meta.get('name') or '')
        if not title:
            control.log(f"AnimeWorld: Missing title for MAL ID {mal_id}", level='info')
            return []

        control.log(f"AnimeWorld: Getting sources for MAL ID {mal_id}, Episode {episode}", level='info')

        start_date = kodi_meta.get('start_date') or ''
        year = start_date.split('-')[0] if start_date else ''

        # AnimeWorld indexes romaji/Italian titles; try the show's alternate
        # titles as well (kodi_meta['query'] is "(Title)|(English Title)").
        titles = self._parse_query_titles(kodi_meta.get('query') or '')
        if not titles:
            titles = [title]
        elif title not in titles:
            titles.insert(0, title)

        try:
            anime = self._find_anime(titles, year=year)
            if not anime:
                control.log(f"AnimeWorld: No matching anime found for '{title}'", level='info')
                return []

            play_url = self._build_play_url(anime)
            if not play_url:
                control.log("AnimeWorld: Failed to build play URL", level='info')
                return []

            html = database.get(self._get_request, 8, play_url, headers={'Referer': self._BASE_URL})
            if not html:
                control.log("AnimeWorld: Empty anime page response", level='info')
                return []

            is_dub = self._is_dub_page(html)
            episode_data = self._collect_episode_data(html, str(episode))
            if not episode_data:
                control.log(f"AnimeWorld: Episode {episode} not found in the server lists, trying inline fallback", level='info')
                fallback = self._extract_inline_sources(html, title, str(episode), is_dub=is_dub)
                control.log(f"AnimeWorld: Inline fallback returned {len(fallback)} sources", level='info')
                return fallback

            sources = self._build_sources(title, str(episode), episode_data, is_dub=is_dub)
            if not sources:
                control.log("AnimeWorld: API extraction returned 0 sources, trying inline fallback", level='info')
                fallback = self._extract_inline_sources(html, title, str(episode), is_dub=is_dub)
                control.log(f"AnimeWorld: Inline fallback returned {len(fallback)} sources", level='info')
                return fallback
            return sources
        except Exception as e:
            control.log(f"AnimeWorld: Unhandled error: {str(e)}", level='info')
            return []

    def _find_anime(self, titles, year=''):
        """Find the best AnimeWorld match through the HTML search page.

        The old /api/search/v2 endpoint now answers with an HTML page, so the
        search goes straight to the /filter page the site itself uses.
        """
        return self._find_anime_from_html(titles, year=year)

    def _normalize_title(self, text):
        text = (text or '').lower()
        text = text.replace('&', ' and ')
        text = re.sub(r'[^a-z0-9]+', ' ', text)
        text = re.sub(r'\s+', ' ', text).strip()
        return text

    def _build_search_keywords(self, title):
        base = (title or '').strip()
        variants = []

        def add(v):
            v = (v or '').strip()
            if v and v not in variants:
                variants.append(v)

        add(base)
        add(base.replace(':', ' '))
        add(base.split(':')[0].strip())

        normalized = self._normalize_title(base)
        add(normalized)
        add(normalized.replace('shippuuden', 'shippuden'))
        add(normalized.replace('ou', 'o'))
        add(normalized.replace('uu', 'u'))

        # token-based fallback (drop punctuation artifacts, keep core words)
        tokens = [t for t in normalized.split(' ') if t not in ('season', 'part')]
        if len(tokens) > 1:
            add(' '.join(tokens))
            add(' '.join(tokens[:2]))

        return variants

    def _find_anime_from_html(self, titles, year=''):
        """HTML search fallback when the API search is unavailable."""
        if isinstance(titles, str):
            titles = [titles]

        best = None
        best_score = -1
        # Try the primary title of every show first, then the fallback variants.
        variants = [self._build_search_keywords(title) for title in titles]
        attempts = []
        for index in range(max((len(v) for v in variants), default=0)):
            for title, title_variants in zip(titles, variants):
                if index < len(title_variants):
                    attempts.append((title, title_variants[index]))

        for title, keyword in attempts:
            candidates = self._search_filter_page(keyword)
            for full, candidate_text in candidates:
                score = self._score_text_match(candidate_text, title, year=year)
                if score > best_score:
                    best_score = score
                    best = full
            # An exact title match is good enough; skip the other variants.
            if best_score >= 13:
                break

        if not best or best_score < 2:
            return None

        parsed = urllib.parse.urlparse(best)
        path = parsed.path.strip('/').split('/')
        if not path:
            return None
        token = path[1] if len(path) > 1 else path[0]
        slug, sep, identifier = token.partition('.')
        if slug and sep and identifier:
            control.log(
                f"AnimeWorld: HTML search hit (score={best_score}, slug={slug})",
                level='info'
            )
            return {'link': slug, 'identifier': identifier}
        # fallback direct url
        return {'link': best}

    def _search_filter_page(self, keyword):
        html = database.get(
            self._get_request,
            8,
            urllib.parse.urljoin(self._BASE_URL, 'filter'),
            data={'keyword': keyword},
            headers={'Referer': self._BASE_URL}
        )
        if not html:
            return []

        soup = BeautifulSoup(html, "html.parser")
        candidates = {}
        for a in soup.find_all('a', href=True):
            href = a.get('href') or ''
            if '/play/' not in href:
                continue
            full = urllib.parse.urljoin(self._BASE_URL, href)
            # data-jtitle holds the clean title; fall back to the link text.
            title_text = (a.get('data-jtitle') or '').strip()
            if not title_text:
                title_text = " ".join(filter(None, [
                    a.get_text(" ", strip=True),
                    a.get('title') or '',
                    a.get('data-jname') or '',
                    a.get('data-name') or ''
                ]))
            current = candidates.get(full)
            # Prefer the entry that carries a real title over the poster link.
            if current is None or (not current[0] and title_text):
                candidates[full] = (bool(title_text), title_text)

        results = []
        for full, (has_title, title_text) in candidates.items():
            parsed = urllib.parse.urlparse(full)
            path = parsed.path.strip('/').split('/')
            token = path[1] if len(path) > 1 else (path[0] if path else '')
            slug = token.partition('.')[0]
            candidate_text = title_text or slug.replace('-', ' ')
            results.append((full, candidate_text))
        return results

    def _score_text_match(self, candidate, title, year=''):
        cand = self._normalize_title(candidate)
        tgt = self._normalize_title(title)
        if not cand or not tgt:
            return 0

        stop = {'season', 'part', 'series', 'tv', 'the', 'nd', 'st', 'rd', 'th'}
        cand_tokens = {t for t in cand.split(' ') if t and t not in stop}
        tgt_tokens = {t for t in tgt.split(' ') if t and t not in stop}
        common = cand_tokens.intersection(tgt_tokens)

        score = len(common) * 3
        if cand_tokens == tgt_tokens:
            score += 10
        elif tgt in cand:
            score += 3
        if year and year in cand:
            score += 1

        # Prefer the subbed entry when a sub and a dub both match equally.
        if self._looks_dub(candidate) and not self._looks_dub(title):
            score -= 1

        target_season = self._extract_season_number(title)
        candidate_season = self._extract_season_number(candidate)
        if target_season:
            if candidate_season:
                if target_season == candidate_season:
                    score += 8
                else:
                    score -= 12
            else:
                score -= 2

        if not common:
            score = 0
        return score

    @staticmethod
    def _looks_dub(text):
        """AnimeWorld marks Italian dubs with an "(ITA)" suffix."""
        return bool(re.search(r'\(\s*ita\s*\)', (text or '').lower()))

    def _extract_season_number(self, text):
        t = (text or '').lower()
        # Examples: "2nd season", "season 2", "third season" (limited words).
        m = re.search(r'(\d+)\s*(?:st|nd|rd|th)?\s*season', t)
        if m:
            return int(m.group(1))
        m = re.search(r'season\s*(\d+)', t)
        if m:
            return int(m.group(1))
        # Sometimes only a trailing number is used in slugs/titles
        # (e.g. jujutsu-kaisen-3). Keep it to plausible season numbers so
        # numeric titles ("86", "Mob Psycho 100") are not read as seasons.
        m = re.search(r'(?:^|[\s\-_])(\d+)(?:$|[\s\-_])', t)
        if m:
            number = int(m.group(1))
            if 2 <= number <= 9:
                return number
        return None

    def _build_play_url(self, anime):
        slug = anime.get('link')
        identifier = anime.get('identifier')
        if slug and identifier:
            return urllib.parse.urljoin(self._BASE_URL, f"play/{slug}.{identifier}")

        direct = anime.get('link')
        if isinstance(direct, str) and direct.startswith('http'):
            return direct
        if isinstance(direct, str):
            return urllib.parse.urljoin(self._BASE_URL, direct.lstrip('/'))
        return None

    @staticmethod
    def _is_dub_page(html):
        """True when the play page describes an Italian dub (Audio: Italiano)."""
        soup = BeautifulSoup(html or "", "html.parser")
        if soup.select_one('dl.meta a[href*="language=it"]'):
            return True
        if soup.select_one('dl.meta a[href*="language=jp"]'):
            return False
        title_tag = soup.find('title')
        if title_tag:
            return '(ita)' in title_tag.get_text().lower()
        return False

    def _collect_episode_data(self, html, episode):
        soup = BeautifulSoup(html, "html.parser")

        server_names = {}
        for tab in soup.select("span.server-tab[data-name]"):
            name = tab.get_text(" ", strip=True)
            if name:
                server_names[tab.get('data-name')] = name

        candidates = [episode]
        if episode.isdigit():
            candidates.extend([str(int(episode)), f"{int(episode)}.0"])

        episode_data = []
        seen_tokens = set()
        for server in soup.select("div.server[data-name]"):
            server_id = (server.get('data-name') or '').strip()
            server_name = (
                server_names.get(server_id)
                or (server.get('data-title') or '').strip()
                or f"server-{server_id}"
            )

            for anchor in server.select('li.episode > a'):
                ep_num = (
                    (anchor.get('data-episode-num') or '').strip()
                    or (anchor.get('data-num') or '').strip()
                    or anchor.get_text(strip=True)
                )
                if ep_num not in candidates:
                    continue

                # data-id is the token expected by api/episode/info.
                token = (anchor.get('data-id') or anchor.get('data-episode-id') or '').strip()
                if not token or token in seen_tokens:
                    continue
                seen_tokens.add(token)

                episode_data.append({
                    'token': token,
                    'server_id': int(server_id) if server_id.isdigit() else -1,
                    'name': server_name,
                    'episode_url': urllib.parse.urljoin(self._BASE_URL, anchor.get('href') or '')
                })

        if not episode_data:
            # Fallback: extract explicit episode URLs like
            # /play/<anime-slug>.<identifier>/<episode-token>
            for episode_url in self._extract_episode_urls(soup, episode):
                episode_data.append({
                    'token': '',
                    'server_id': -1,
                    'name': '',
                    'episode_url': episode_url
                })

        return episode_data

    def _build_sources(self, title, episode, episode_data, is_dub=False):
        sources = []
        seen = set()

        for ep in episode_data:
            extracted = []
            server_name = ep.get('name') or ''
            token = ep.get('token')

            if token:
                info_url = urllib.parse.urljoin(
                    self._BASE_URL,
                    'api/episode/info?id={0}'.format(urllib.parse.quote(token))
                )
                response = database.get(
                    self._get_request,
                    8,
                    info_url,
                    headers={'Referer': self._BASE_URL}
                )
                payload = {}
                if response:
                    try:
                        payload = json.loads(response)
                    except (json.JSONDecodeError, TypeError):
                        payload = {}

                grabber = (payload.get('grabber') or '').strip()
                if grabber:
                    extracted.append({'name': server_name, 'link': grabber})
                else:
                    target = (payload.get('target') or '').strip()
                    if target:
                        target_url = urllib.parse.urljoin(self._BASE_URL, target)
                        player_html = database.get(
                            self._get_request,
                            8,
                            target_url,
                            headers={'Referer': self._BASE_URL}
                        )
                        if player_html:
                            for src in self._extract_inline_sources(player_html, title, episode, is_dub=is_dub):
                                extracted.append({'name': server_name, 'link': src.get('hash') or ''})

            # Fallback: scrape the episode page itself for embeds.
            if not extracted and ep.get('episode_url'):
                episode_html = database.get(
                    self._get_request,
                    8,
                    ep['episode_url'],
                    headers={'Referer': self._BASE_URL}
                )
                if episode_html:
                    for src in self._extract_inline_sources(episode_html, title, episode, is_dub=is_dub):
                        extracted.append({'name': server_name, 'link': src.get('hash') or ''})

            for item in extracted:
                link = (item.get('link') or '').strip()
                if not link:
                    continue
                if link in seen:
                    continue
                source = self._build_source_item(
                    title,
                    episode,
                    link,
                    item.get('name') or '',
                    is_dub=is_dub
                )
                if not source:
                    continue
                seen.add(link)
                sources.append(source)

        control.log(f"AnimeWorld: Returning {len(sources)} sources", level='info')
        return sources

    def _build_source_item(self, title, episode, link, name_hint='', is_dub=False):
        host = source_utils.get_embedhost(link)
        language = 'DUB ITA' if is_dub else 'SUB ITA'
        if self._is_direct_link(link):
            return {
                'release_title': '{0} - Ep {1}'.format(title, episode),
                'hash': link,
                'type': 'direct',
                'quality': 0,
                'debrid_provider': '',
                'provider': 'animeworld',
                'size': 'NA',
                'seeders': 0,
                'byte_size': 0,
                'info': [name_hint or host or 'direct', language],
                'lang': 3 if is_dub else 2,
                'channel': 3,
                'sub': 1
            }
        if self._is_supported_embed(link):
            return {
                'release_title': '{0} - Ep {1}'.format(title, episode),
                'hash': link,
                'type': 'embed',
                'quality': 0,
                'debrid_provider': '',
                'provider': 'animeworld',
                'size': 'NA',
                'seeders': 0,
                'byte_size': 0,
                'info': [name_hint or host or 'embed', language],
                'lang': 3 if is_dub else 2,
                'channel': 3,
                'sub': 1
            }
        return None

    @staticmethod
    def _is_direct_link(link):
        low = link.lower().split('?', 1)[0]
        return any(low.endswith(ext) for ext in ('.m3u8', '.mp4', '.mkv', '.webm'))

    def _is_supported_embed(self, link):
        low = link.lower()
        parsed = urllib.parse.urlparse(link)
        domain = (parsed.netloc or '').lower()
        path = (parsed.path or '').lower()

        if any(domain.endswith(x) for x in ('animeworld.ac', 'static.animeworld.ac', 'ad.a-ads.com')):
            return False
        if any(path.endswith(x) for x in ('.css', '.js', '.png', '.jpg', '.jpeg', '.svg', '.woff', '.woff2')):
            return False

        from resources.lib.ui import embed_extractor
        return any(low.startswith(prefix.lower()) for prefix in embed_extractor._EMBED_EXTRACTORS.keys())

    def _extract_episode_urls(self, soup, episode):
        episode_urls = []
        seen = set()

        candidates = [episode]
        if episode.isdigit():
            candidates.extend([str(int(episode)), f"{int(episode)}.0"])

        for anchor in soup.find_all('a', href=True):
            href = anchor.get('href') or ''
            if '/play/' not in href:
                continue
            # episode number can be in attributes or visible text
            ep_num = (
                (anchor.get('data-episode-num') or '').strip()
                or (anchor.get('data-num') or '').strip()
                or anchor.get_text(strip=True)
            )
            if ep_num not in candidates:
                continue

            full = urllib.parse.urljoin(self._BASE_URL, href)
            if full in seen:
                continue
            seen.add(full)
            episode_urls.append(full)

        return episode_urls

    def _extract_inline_sources(self, html, title, episode, is_dub=False):
        """Fallback extractor when API/server blocks are unavailable."""
        soup = BeautifulSoup(html, "html.parser")
        candidates = []
        seen = set()

        def push_link(url):
            if not url:
                return
            url = url.strip()
            if not url or url.startswith('javascript:'):
                return
            full = urllib.parse.urljoin(self._BASE_URL, url)
            if full in seen:
                return
            seen.add(full)
            candidates.append(full)

        for iframe in soup.find_all('iframe'):
            push_link(iframe.get('src'))

        for tag in soup.find_all(True):
            push_link(tag.get('data-link'))
            push_link(tag.get('data-href'))
            href = tag.get('href')
            if href:
                href_low = href.lower()
                if any(href_low.endswith(x) for x in ('.css', '.js', '.png', '.jpg', '.jpeg', '.svg', '.woff', '.woff2')):
                    continue
                if any(x in href_low for x in ('/embed', '/player', '/stream', '.m3u8', '.mp4')):
                    push_link(href)

        sources = []
        for link in candidates:
            source = self._build_source_item(title, episode, link, '', is_dub=is_dub)
            if source:
                sources.append(source)
        return sources
