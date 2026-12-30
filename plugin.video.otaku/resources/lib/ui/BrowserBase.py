"""BrowserBase.py - Scraper Base Class
======================================
Common utilities shared by all page/scraper modules:
pagination, URL construction, HTTP helpers, and encoding.
"""

# -*- coding: utf-8 -*-
import base64
import re
import urllib.parse

from resources.lib.ui import client, control, database, utils


# ═══════════════════════════════════════════════════════════════════════════
#  BrowserBase - Paging, URL Helpers & HTTP Wrappers
# ═══════════════════════════════════════════════════════════════════════════

class BrowserBase(object):
    _BASE_URL = None

    # Full embed host list applied on metadata schema bumps only
    # (see ``database_sync.SyncDatabase.check_database_version``).
    EMBED_SERVERS_DEFAULT = (
        'doodstream', 'filelions', 'filemoon', 'hd-1', 'hd-2', 'hd-3', 'iga', 'kwik',
        'megacloud', 'megaf', 'moonf', 'mp4upload', 'mp4u', 'mycloud', 'noads',
        'noadsalt', 'swish', 'streamtape', 'streamwish', 't-cloud', 'vidcdn',
        'vidhide', 'vidplay', 'vidsrc', 'vidstream', 'yourupload', 'zto'
    )

    @staticmethod
    def _fetch_watch_order(mal_id):
        """MAL ids in watch order from chiaki.site, [] if it has none, None if the site didn't answer."""
        response = client.get(f'https://chiaki.site/?/tools/watch_order/id/{mal_id}')
        if not response:
            return [] if response.status_code == 404 else None  # 404: the site doesn't have the title
        from bs4 import BeautifulSoup  # here: importing it takes about a second, every scraper loads this file
        soup = BeautifulSoup(response.text, 'html.parser')
        if soup.find('tr', {'data-id': str(mal_id)}) is None:
            return []
        links = soup.find_all('a', href=re.compile(r'https://myanimelist\.net/anime/\d+'))
        return list(dict.fromkeys(re.search(r'/anime/(\d+)', link['href']).group(1) for link in links))

    @staticmethod
    def get_watch_order_ids(mal_id):
        # The site blocks an address for hours after a few requests, so keep each answer for a week
        return database.get(BrowserBase._fetch_watch_order, 168, str(mal_id))

    @staticmethod
    def handle_paging(hasnextpage, base_url, page):
        if not hasnextpage or not control.is_addon_visible() and control.getBool('widget.hide.nextpage'):
            return []

        next_page = page + 1
        name = "Next Page (%d)" % next_page
        next_url = re.sub(r'page=%d', f'page={next_page}', base_url)
        url_path, sep, query = next_url.partition('?')

        try:
            from resources.lib import Main
            plugin_path = getattr(Main, 'plugin_url', '')
            if plugin_path and plugin_path.startswith(url_path):
                url_path = plugin_path
        except Exception:
            pass

        next_url = url_path + (sep + query if query else '')
        return [utils.allocate_item(name, next_url, True, False, [], 'next.png', {'plot': name}, 'next.png')]

    @staticmethod
    def mal_list_score(res):
        """(score, votes) from a MAL/Tenrai anime entry for the score sources; (0, 0) when MAL has no score yet."""
        score = res.get('score')
        if not isinstance(score, (int, float)) or not score:
            return 0, 0
        return float(score), res['scored_by'] if isinstance(res.get('scored_by'), int) else 0

    @staticmethod
    def open_completed():
        import json
        try:
            with open(control.completed_json) as file:
                completed = json.load(file)
        except FileNotFoundError:
            completed = {}
        return completed

    @staticmethod
    def duration_to_seconds(duration_str):
        # Regular expressions to match hours, minutes, and seconds
        hours_pattern = re.compile(r'(\d+)\s*hr')
        minutes_pattern = re.compile(r'(\d+)\s*min')
        seconds_pattern = re.compile(r'(\d+)\s*sec')

        # Extract hours, minutes, and seconds
        hours_match = hours_pattern.search(duration_str)
        minutes_match = minutes_pattern.search(duration_str)
        seconds_match = seconds_pattern.search(duration_str)

        # Convert to integers, default to 0 if not found
        hours = int(hours_match.group(1)) if hours_match else 0
        minutes = int(minutes_match.group(1)) if minutes_match else 0
        seconds = int(seconds_match.group(1)) if seconds_match else 0

        # Calculate total duration in seconds
        total_seconds = hours * 3600 + minutes * 60 + seconds

        return total_seconds

    @staticmethod
    def _clean_title(text):
        return text.replace(u'×', ' x ')

    @staticmethod
    def _parse_query_titles(query):
        """Titles from the '(Title1)|(Title2)' format, without duplicates."""
        titles = re.findall(r'\(([^)]+)\)', query) or [query]
        unique = {}
        for title in titles:
            title = title.strip()
            if title:
                unique.setdefault(title.lower(), title)
        return list(unique.values())

    @staticmethod
    def _build_title_query(titles):
        return '|'.join(f'({title})' for title in titles)

    @staticmethod
    def clean_embed_title(text):
        return re.sub(r'\W', '', text).lower()

    def _to_url(self, url=''):
        assert self._BASE_URL is not None, "Must be set on inherentance"

        if url.startswith("/"):
            url = url[1:]
        return "%s/%s" % (self._BASE_URL, url)

    @staticmethod
    def _send_request(url, data=None, headers=None):
        if data:
            response = client.post(url, data=data, headers=headers)
        else:
            response = client.get(url, headers=headers)
        return response.text if response else None

    def _post_request(self, url, data={}, headers=None):
        return self._send_request(url, data, headers)

    def _get_request(self, url, data=None, headers=None):
        if data:
            url = "%s?%s" % (url, urllib.parse.urlencode(data))
        return self._send_request(url, data=None, headers=headers)

    @staticmethod
    def _get_redirect_url(url, headers=None):
        if headers is None:
            headers = {}
        response = client.get(url, redirect=False, headers=headers)
        if response:
            return response.headers.get('Location')
        return ''

    @staticmethod
    def _bencode(text):
        return (base64.b64encode(control.bin(text))).decode('latin-1')

    @staticmethod
    def _bdecode(text, binary=False):
        dec = base64.b64decode(text)
        return dec if binary else dec.decode('latin-1')

    @staticmethod
    def _get_origin(url):
        purl = urllib.parse.urlparse(url)
        return '{0}://{1}'.format(purl.scheme, purl.netloc)

    @staticmethod
    def _get_size(size=0):
        power = 1024.0
        n = 0
        power_labels = {0: 'B', 1: 'KB', 2: 'MB', 3: 'GB'}
        while size > power:
            size /= power
            n += 1
        return '{0:.2f} {1}'.format(size, power_labels[n])

    @staticmethod
    def _sphinx_clean(text):
        text = text.replace('+', r'\+')
        text = text.replace('-', r'\-')
        text = text.replace('!', r'\!')
        text = text.replace('^', r'\^')
        text = text.replace('"', r'\"')
        text = text.replace('~', r'\~')
        text = text.replace('*', r'\*')
        text = text.replace('?', r'\?')
        text = text.replace(':', r'\:')
        return text

    @staticmethod
    def embeds():
        return control.getStringList('embed.config')
