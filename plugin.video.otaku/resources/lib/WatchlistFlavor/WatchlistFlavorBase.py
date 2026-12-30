import pickle
import random
import time

from resources.lib.ui import control, client, database, utils, next_up


class WatchlistFlavorBase:
    _URL = None
    _TITLE = None
    _NAME = None
    _IMAGE = None

    def __init__(self, auth_var=None, username=None, password=None, user_id=None, token=None, refresh=None, sort=None, order=None):
        self.auth_var = auth_var
        self.username = username
        self.password = password
        self.user_id = user_id
        self.token = token
        self.refresh = refresh
        self.sort = sort
        self.order = order
        self.title_lang = ["romaji", 'english'][control.getInt("titlelanguage")]

    @classmethod
    def name(cls):
        return cls._NAME

    @property
    def flavor_name(self):
        return self._NAME

    @property
    def url(self):
        return self._URL

    @property
    def title(self):
        return self._TITLE

    @property
    def image(self):
        return self._IMAGE

    @staticmethod
    def login():
        raise NotImplementedError('Should Not be called Directly')

    @staticmethod
    def get_watchlist_status(status, next_up, offset, page, cache_only=False):
        raise NotImplementedError('Should Not be called Directly')

    @staticmethod
    def watchlist():
        raise NotImplementedError('Should Not be called Directly')

    def _should_refresh_cache(self):
        """Check the API's activity endpoint to see if the watchlist has changed remotely.
        Uses rate-limiting (2 min) so we don't hit the API on every page navigation.
        Returns True if the cache was invalidated (data changed remotely)."""
        from resources.lib.ui.database import (
            get_watchlist_activity, save_watchlist_activity,
            clear_watchlist_cache, is_cache_valid
        )

        # Rate limit: only check the activity API every 2 minutes
        stored = get_watchlist_activity(self._NAME)
        if stored and is_cache_valid(stored['last_checked'], 0.033):  # 0.033 hours ~ 2 minutes
            return False  # Recently checked, trust current cache

        try:
            remote_timestamp = self.get_last_activity_timestamp()
        except Exception:
            # On error (network issue, etc.), don't invalidate — serve stale cache
            return False

        if not remote_timestamp:
            return False

        if stored and str(stored['activity_timestamp']) == str(remote_timestamp):
            # Activity hasn't changed since last check, just update the check time
            save_watchlist_activity(self._NAME, remote_timestamp)
            return False

        # Activity changed! Clear all watchlist caches for this service and save new timestamp
        control.log(f"[{self._NAME}] Watchlist activity changed remotely, refreshing cache", level='info')
        clear_watchlist_cache(self._NAME)
        save_watchlist_activity(self._NAME, remote_timestamp)
        return True

    def get_last_activity_timestamp(self):
        """Override in subclass to return a timestamp/hash from a lightweight API call.
        Used to detect remote changes without re-fetching the full watchlist.
        Should return a string that changes whenever the user's anime list is modified."""
        return None

    def build_next_up_item(self, data):
        """
        Shared Next Up episode item builder used by all watchlist flavors.

        Args:
            data: dict with keys:
                - mal_id (str/int or None)
                - anilist_id (str/int or None)
                - kitsu_id (str/int or None, optional)
                - progress (int): episodes watched
                - show_title (str): show name
                - total_eps (int): total episodes (0 = unknown/ongoing)
                - poster (str or None): poster URL
                - is_movie (bool): whether this is a movie
                - next_airing_episode (int or None): AniList's next airing ep number
                - next_airing_at (int or None): Unix time that episode airs
                - average_score (float or None): 0-10 scale
                - average_score_source (str): where average_score is from ('MAL', 'AniList', ...)
                - duration (int or None): episode duration in seconds
                - genres (list or None)
                - studios (list or None): list of studio name strings
                - status (str or None)
                - country (str or None)
                - start_date (dict or None): {'year', 'month', 'day'}
                - year (int or None)
                - characters (list or None): [{'name', 'role', 'thumbnail', 'index'}]
                - trailer (str or None): full plugin URL
                - mpaa (str or None)

        Returns:
            Parsed view item dict, or None if episode should be skipped.
        """
        from resources.lib import MetaBrowser

        mal_id = data.get('mal_id')
        anilist_id = data.get('anilist_id')
        kitsu_id = data.get('kitsu_id')
        progress = data.get('progress', 0)
        show_title = data.get('show_title', '')
        total_eps = data.get('total_eps', 0)
        poster = data.get('poster')
        next_airing_episode = anilist_next = data.get('next_airing_episode')
        if next_airing_episode and mal_id and data.get('next_airing_at'):
            # AniList may number episodes differently from MAL; use MAL's numbering
            from resources.lib.ui import airing_info
            next_airing_episode = airing_info.mal_episode_number(mal_id, next_airing_episode, data['next_airing_at'])

        next_ep_num = progress + 1
        s = next_up.settings()
        hide_unaired = not control.getBool('playlist.unaired') and not s['include_upcoming']

        # Broadcast start of the next episode: AniList's next airing one, or a recent one that may still be on air.
        # AniList moves nextAiringEpisode on when an episode starts; it only counts as aired once it has finished.
        air_start, air_length = None, None
        if next_airing_episode and next_ep_num == next_airing_episode:
            air_start = data.get('next_airing_at')
        elif next_airing_episode and anilist_next and next_ep_num < next_airing_episode:
            from resources.lib.ui import airing_info
            air_start, air_length = airing_info.episode_air_time(
                anilist_id, next_ep_num + anilist_next - next_airing_episode, anilist_next, data.get('next_airing_at'))
        airs_until = air_start + (air_length or data.get('duration') or 24 * 60) if air_start else None
        on_air = bool(airs_until) and next_ep_num < (next_airing_episode or 0) and time.time() < airs_until

        # Check if we should limit to aired episodes only
        # Use AniList's nextAiringEpisode when available (no extra API call needed)
        if hide_unaired:
            if on_air or (next_airing_episode and next_ep_num >= next_airing_episode):
                return None

        # Skip if next episode would be beyond known total
        if total_eps > 0 and next_ep_num > total_eps:
            return None

        # Get episode metadata via MetaBrowser (centralized for all watchlists)
        episode_meta = MetaBrowser.get_next_up_meta(mal_id, next_ep_num, airing_at=air_start) if mal_id else {}
        if episode_meta.get('airing_at_conflict'):
            # AniList's episode numbering differs from MAL's for this show; ignore it.
            next_airing_episode = None
            air_start = airs_until = None
            on_air = False

        # Fallback: if episode has an aired date in the future, hide it
        if hide_unaired and episode_meta.get('aired'):
            from resources.lib.indexers import should_hide_unaired_episode
            if should_hide_unaired_episode(episode_meta['aired']):
                return None

        # If the episode wasn't found in any provider but the show has other
        # episodes, it almost certainly hasn't aired yet — skip it.
        aired_per_anilist = bool(next_airing_episode) and next_ep_num < next_airing_episode and not on_air
        if hide_unaired and episode_meta.get('not_yet_aired') and not aired_per_anilist:
            return None

        # Get season number
        season = utils.get_season([show_title], mal_id) if show_title and mal_id else 1

        # Build the display title: "Show Name 01x13 - Episode Title"
        season_str = str(season).zfill(2)
        ep_str = str(next_ep_num).zfill(2)
        ep_title = episode_meta.get('title', f'Episode {next_ep_num}')

        aired = episode_meta.get('aired', '')
        unaired = next_up.is_unaired(aired, next_ep_num, episode_meta.get('not_yet_aired'), next_airing_episode, airs_until=airs_until)

        if s['label_style'] == 1 and not data.get('is_movie'):
            display_title = next_up.build_label(season, next_ep_num, ep_title, aired, unaired, clean=control.getBool('interface.cleantitles'), settings=s, airing_at=air_start)
        elif control.getBool('interface.cleantitles'):
            display_title = f"{show_title} {season_str}x{ep_str}"
        else:
            display_title = f"{show_title} {season_str}x{ep_str} - {ep_title}"

        # Get artwork from show meta database
        show_meta = database.get_show_meta(mal_id) if mal_id else None
        art = pickle.loads(show_meta['art']) if show_meta else {}

        # Fanart
        # Keep the list so xbmc_add_dir applies the user's fanart selection (or the random default)
        fanart = art.get('fanart') or poster

        # Landscape (show-level widescreen thumbnail)
        landscape = None
        if art.get('thumb'):
            landscape = random.choice(art['thumb']) if isinstance(art['thumb'], list) else art['thumb']

        # Episode thumbnail
        ep_thumb = episode_meta.get('image')

        # Main image fallback: episode thumbnail → landscape → poster
        ep_image = ep_thumb or landscape or poster

        # Episode plot
        ep_plot = episode_meta.get('plot', '')
        if not ep_plot:
            ep_plot = f"Episode {next_ep_num} of {show_title}"

        # Rating: prefer episode rating, fallback to show rating
        ep_rating = episode_meta.get('rating')
        info_rating = None
        if ep_rating:
            info_rating = {'score': ep_rating, 'source': episode_meta.get('rating_source', '')}
        elif data.get('average_score'):
            info_rating = {'score': data['average_score'], 'source': data.get('average_score_source') or ''}

        # Premiered/year from start_date
        premiered = None
        year = data.get('year')
        if data.get('start_date'):
            sd = data['start_date']
            if isinstance(sd, dict):
                try:
                    premiered = '{}-{:02}-{:02}'.format(
                        int(sd.get('year', 0) or 0),
                        int(sd.get('month', 1) or 1),
                        int(sd.get('day', 1) or 1)
                    )
                    year = int(sd.get('year', 0) or 0) if sd.get('year') else year
                except (TypeError, ValueError):
                    pass

        # UniqueIDs
        unique_ids = {}
        if anilist_id:
            unique_ids['anilist_id'] = str(anilist_id)
            unique_ids.update(database.get_unique_ids(anilist_id, 'anilist_id'))
        if mal_id:
            unique_ids['mal_id'] = str(mal_id)
            unique_ids.update(database.get_unique_ids(mal_id, 'mal_id'))
        if kitsu_id:
            unique_ids['kitsu_id'] = str(kitsu_id)
            unique_ids.update(database.get_unique_ids(kitsu_id, 'kitsu_id'))

        # Build info dict
        info = {
            'UniqueIDs': unique_ids,
            'title': display_title,
            'tvshowtitle': show_title,
            'season': season,
            'episode': next_ep_num,
            'plot': ep_plot,
            'duration': data.get('duration'),
            'status': data.get('status'),
            'mediatype': 'episode',
        }

        # Add optional fields
        if aired:
            info['aired'] = aired
        if info_rating:
            info['rating'] = info_rating
        if data.get('genres'):
            info['genre'] = data['genres']
        if data.get('studios'):
            info['studio'] = data['studios']
        if data.get('country'):
            info['country'] = [data['country']] if isinstance(data['country'], str) else data['country']
        if premiered:
            info['premiered'] = premiered
        if year:
            info['year'] = year
        if data.get('characters'):
            info['cast'] = data['characters']
        if data.get('trailer'):
            info['trailer'] = data['trailer']
        if data.get('mpaa'):
            info['mpaa'] = data['mpaa']

        # Build the base item with all artwork
        base = {
            "name": display_title,
            "url": f"play/{mal_id}/{next_ep_num}" if mal_id else f"watchlist_to_ep/{anilist_id or kitsu_id}/{progress}",
            "image": ep_image,
            "info": info,
            "fanart": fanart,
            "poster": poster
        }

        if ep_thumb:
            base['thumb'] = ep_thumb
        if art.get('banner'):
            base['banner'] = art['banner']
        if landscape:
            base['landscape'] = landscape
        if art.get('clearart'):
            clearart = art['clearart']
            base['clearart'] = random.choice(clearart) if isinstance(clearart, list) else clearart
        if art.get('clearlogo'):
            clearlogo = art['clearlogo']
            base['clearlogo'] = random.choice(clearlogo) if isinstance(clearlogo, list) else clearlogo

        # Handle movies
        if data.get('is_movie') and mal_id:
            base['url'] = f'play_movie/{mal_id}/'
            base['info']['mediatype'] = 'movie'

        item = utils.parse_view(base, False, True, dub=False)
        if item is not None:
            item['nextup_aired'] = aired or ''
            item['nextup_unaired'] = unaired
            item['nextup_airs_at'] = air_start or 0
            if mal_id and not data.get('is_movie'):
                item['cm'] = WatchlistFlavorBase._next_up_browse_menu(mal_id, progress)
            if not data.get('is_movie'):
                # Skins show "Episode x/TotalEpisodes"; '?' while the season length is unconfirmed
                item['properties'] = {'TotalEpisodes': total_eps if total_eps and total_eps > 0 else '?'}
                # An episode still on air isn't counted until it has finished
                unwatched = WatchlistFlavorBase.unwatched_aired(progress, total_eps, data.get('status'), next_ep_num if on_air else next_airing_episode)
                if unwatched:
                    item['properties']['UnWatchedEpisodes'] = unwatched  # skins show "x Unwatched"
                # With a known AniList air time the date is local and the time follows: "Sunday December 13, 2026, 3:00 AM"
                aired_date = next_up.long_air_date(aired, air_start)
                if aired_date:
                    item['properties']['AiredDate'] = aired_date  # skins show "Aired Sunday December 6, 2026"
                if unaired:
                    item['properties']['AiredUpcoming'] = 'true'  # "Airs" instead of "Aired"
                if control.getBool('widget.airing.info'):
                    from resources.lib.ui import airing_info
                    airing = {'status': data.get('anilist_status'), 'endDate': data.get('end_date')}
                    if next_airing_episode and data.get('next_airing_at'):
                        airing['nextAiringEpisode'] = {'episode': next_airing_episode, 'airingAt': data['next_airing_at']}
                    item['properties'].update(airing_info.build_properties(mal_id, airing, data.get('status'), total_eps))
        return item

    @staticmethod
    def _next_up_browse_menu(mal_id, progress):
        """Context entry that opens the show's episode list.

        ActivateWindow works from home-screen widgets as well as inside Otaku.
        """
        plugin = f'plugin://{control.ADDON_ID}'
        return [('Browse Season', f'ActivateWindow(Videos,{plugin}/animes/{mal_id}/{progress},return)')]

    @staticmethod
    def _sort_and_page_next_up(items, offset, page, paging_enabled, per_page, next_page_fn):
        """Sort fully built Next Up items by air date, then slice the requested page.

        next_page_fn(next_offset, page) returns the list holding the Next Page item.
        """
        results = next_up.sort_items([item for item in items if item is not None])
        if paging_enabled and per_page > 0:
            next_offset = offset + per_page
            page_items = results[offset:next_offset]
            if next_offset < len(results):
                page_items += next_page_fn(next_offset, page)
            return page_items
        return results

    @staticmethod
    def _extract_anilist_enrichment(anilist_res):
        """Extract common metadata from AniList enrichment data used by all non-AniList flavors."""
        if not anilist_res:
            return {}

        data = {}

        # Score (AniList uses 0-100, convert to 0-10)
        if anilist_res.get('averageScore'):
            data['average_score'] = anilist_res['averageScore'] / 10.0
            data['average_score_source'] = 'AniList'

        # Duration (AniList gives minutes, convert to seconds)
        if anilist_res.get('duration'):
            data['duration'] = anilist_res['duration'] * 60 if isinstance(anilist_res['duration'], int) else anilist_res['duration']

        # Genres
        if anilist_res.get('genres'):
            data['genres'] = anilist_res['genres']

        # Studios
        if anilist_res.get('studios'):
            studios = anilist_res['studios']
            if isinstance(studios, list):
                data['studios'] = [s.get('name') for s in studios]
            elif isinstance(studios, dict) and 'edges' in studios:
                data['studios'] = [s['node'].get('name') for s in studios['edges']]

        # Status
        if anilist_res.get('status'):
            data['status'] = anilist_res['status']
            data['anilist_status'] = anilist_res['status']  # knows Hiatus and Cancelled; flavors keep their own status
        if anilist_res.get('endDate'):
            data['end_date'] = anilist_res['endDate']

        # Country
        if anilist_res.get('countryOfOrigin'):
            data['country'] = anilist_res['countryOfOrigin']

        # Start date
        if anilist_res.get('startDate') and isinstance(anilist_res['startDate'], dict):
            data['start_date'] = anilist_res['startDate']
            if anilist_res['startDate'].get('year'):
                data['year'] = int(anilist_res['startDate']['year'])

        # Characters/Cast
        if anilist_res.get('characters') and anilist_res['characters'].get('edges'):
            try:
                cast = []
                for i, x in enumerate(anilist_res['characters']['edges']):
                    role = x['node']['name']['userPreferred']
                    actor = x['voiceActors'][0]['name']['userPreferred']
                    actor_hs = x['voiceActors'][0]['image'].get('large', '')
                    cast.append({'name': actor, 'role': role, 'thumbnail': actor_hs, 'index': i})
                if cast:
                    data['characters'] = cast
            except (IndexError, KeyError, TypeError):
                pass

        # Trailer
        if anilist_res.get('trailer'):
            try:
                if anilist_res['trailer']['site'] == 'youtube':
                    data['trailer'] = f"plugin://plugin.video.youtube/play/?video_id={anilist_res['trailer']['id']}"
                else:
                    data['trailer'] = f"plugin://plugin.video.dailymotion_com/?url={anilist_res['trailer']['id']}&mode=playVideo"
            except (KeyError, TypeError):
                pass

        # MPAA
        if anilist_res.get('countryOfOrigin'):
            data['mpaa'] = anilist_res['countryOfOrigin']

        # Next airing episode (for unaired episode filtering)
        if anilist_res.get('nextAiringEpisode') and anilist_res['nextAiringEpisode'].get('episode'):
            data['next_airing_episode'] = anilist_res['nextAiringEpisode']['episode']
            if anilist_res['nextAiringEpisode'].get('airingAt'):
                data['next_airing_at'] = anilist_res['nextAiringEpisode']['airingAt']

        # AniList ID
        if anilist_res.get('id'):
            data['anilist_id'] = anilist_res['id']

        # Poster from AniList
        if anilist_res.get('coverImage'):
            data['poster'] = anilist_res['coverImage'].get('extraLarge') or anilist_res['coverImage'].get('large')

        return data

    def _get_mapping_id(self, mal_id, flavor):
        show = database.get_show(mal_id)
        mapping_id = show[flavor] if show and show.get(flavor) else self.get_flavor_id_vercel(mal_id, flavor)
        if not mapping_id:
            mapping_id = self.get_flavor_id_findmyanime(mal_id, flavor)
        return mapping_id

    @staticmethod
    def get_flavor_id_vercel(mal_id, flavor):
        params = {
            'type': "mal",
            "id": mal_id
        }
        response = client.get('https://armkai.vercel.app/api/search', params=params)
        res = response.json() if response else {}
        flavor_id = res.get(flavor[:-3])
        database.add_mapping_id(mal_id, flavor, flavor_id)
        return flavor_id

    @staticmethod
    def get_flavor_id_findmyanime(mal_id, flavor):
        if flavor == 'anilist_id':
            mapping = 'Anilist'
        elif flavor == 'mal_id':
            mapping = 'MyAnimeList'
        elif flavor == 'kitsu_id':
            mapping = 'Kitsu'
        else:
            mapping = None
        params = {
            'id': mal_id,
            'providor': 'MyAnimeList'
        }
        response = client.get('https://find-my-anime.dtimur.de/api', params=params)
        res = response.json() if response else []
        flavor_id = res[0]['providerMapping'].get(mapping) if res else None
        database.add_mapping_id(mal_id, flavor, flavor_id)
        return flavor_id

    @staticmethod
    def get_flavor_id_simkl(mal_id, flavor):
        from resources.lib.indexers.simkl import SIMKLAPI
        ids = SIMKLAPI().get_mapping_ids_from_simkl(flavor, mal_id)
        flavor_id = ids[flavor]
        database.add_mapping_id(mal_id, flavor, flavor_id)
        return flavor_id

    @staticmethod
    def anime_season(start_season=None, start_date=None):
        """Airing season label like 'Fall 2026', from MAL's start_season or else the start date's month."""
        if isinstance(start_season, dict) and start_season.get('season') and start_season.get('year'):
            return f"{str(start_season['season']).capitalize()} {start_season['year']}"
        year = month = None
        if isinstance(start_date, dict):
            year, month = start_date.get('year'), start_date.get('month')
        elif start_date:
            parts = str(start_date).split('-')
            if len(parts) > 1 and parts[0].isdigit() and parts[1].isdigit():
                year, month = parts[0], parts[1]
        if not year or not month or not 1 <= int(month) <= 12:
            return None
        return f"{('Winter', 'Spring', 'Summer', 'Fall')[(int(month) - 1) // 3]} {year}"

    @staticmethod
    def aired_known(total_eps, status, next_airing_episode):
        """Whether unwatched_aired can count the aired episodes (else it returns 0)."""
        return bool(next_airing_episode) or (
            str(status or '').lower() in ('finished_airing', 'finished') and bool(total_eps and total_eps > 0))

    @staticmethod
    def unwatched_aired(watched, total_eps, status, next_airing_episode):
        """Episodes that have aired but are not watched yet, or 0 when the aired count is unknown."""
        if next_airing_episode:
            aired = int(next_airing_episode) - 1
        elif str(status or '').lower() in ('finished_airing', 'finished') and total_eps and total_eps > 0:
            aired = total_eps
        else:
            return 0
        if total_eps and total_eps > 0:
            aired = min(aired, total_eps)
        return max(aired - (watched or 0), 0)
