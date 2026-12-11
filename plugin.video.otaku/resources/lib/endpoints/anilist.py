import json
import time
from resources.lib.ui import client, control


class Anilist:
    _BASE_URL = "https://graphql.anilist.co"

    def get_anilist_by_mal_ids(self, mal_ids, page=1, media_type="ANIME"):
        query = '''
        query ($page: Int, $malIds: [Int], $type: MediaType) {
          Page(page: $page) {
            pageInfo {
              hasNextPage
              total
            }
            media(idMal_in: $malIds, type: $type) {
              id
              idMal
              title {
                romaji
                english
              }
              coverImage {
                extraLarge
              }
              bannerImage
              startDate {
                year
                month
                day
              }
              endDate {
                year
                month
                day
              }
              description
              synonyms
              format
              episodes
              status
              genres
              duration
              countryOfOrigin
              averageScore
              characters(
                page: 1
                sort: ROLE
                perPage: 10
              ) {
                edges {
                  node {
                    name {
                      userPreferred
                    }
                  }
                  voiceActors(language: JAPANESE) {
                    name {
                      userPreferred
                    }
                    image {
                      large
                    }
                  }
                }
              }
              studios {
                edges {
                  node {
                    name
                  }
                }
              }
              nextAiringEpisode {
                episode
                airingAt
              }
              trailer {
                id
                site
              }
              stats {
                scoreDistribution {
                  score
                  amount
                }
              }
            }
          }
        }
        '''

        all_media = []
        page = 1
        while True:
            variables = {
                "page": page,
                "malIds": mal_ids,
                "type": media_type
            }
            result = client.request(self._BASE_URL, post={'query': query, 'variables': variables}, jpost=True)
            if not result:
                break
            results = json.loads(result)
            page_data = results.get('data', {}).get('Page', {})
            media = page_data.get('media', [])
            all_media.extend(media)
            has_next = page_data.get('pageInfo', {}).get('hasNextPage', False)
            if not has_next:
                break
            page += 1
        return all_media

    def get_enrichment_for_mal_ids(self, mal_ids):
        """
        Get AniList enrichment data using DB cache first, fetching only missing IDs from API.
        Returns list of AniList media objects (same format as get_anilist_by_mal_ids).
        """
        if not mal_ids:
            return []

        from resources.lib.ui.database import get_anilist_enrichment_batch, save_anilist_enrichment_batch

        # Check cache for existing data
        cached = get_anilist_enrichment_batch(mal_ids)
        now = int(time.time())
        fresh_ids = {mid for mid, item in cached.items() if not self._next_airing_stale(item, now)}
        missing = [mid for mid in mal_ids if int(mid) not in fresh_ids]

        # Fetch missing from AniList API
        if missing:
            try:
                fresh = self.get_anilist_by_mal_ids(missing)
                if fresh:
                    save_anilist_enrichment_batch(fresh)
                    for item in fresh:
                        mal_id = item.get('idMal')
                        if mal_id:
                            cached[int(mal_id)] = item
            except Exception as e:
                control.log(f'AniList enrichment fetch failed: {e}', 'warning')

            # If AniList is unavailable, fall back to older cached data rather than none.
            absent = [mid for mid in missing if int(mid) not in cached]
            if absent:
                for mal_id, item in get_anilist_enrichment_batch(absent, max_age_hours=24 * 365).items():
                    cached.setdefault(mal_id, item)

        return list(cached.values())

    def get_recent_airings(self, anilist_id, before):
        """Up to 5 latest broadcasts of a show before Unix time 'before', newest first.

        Each is {'episode', 'airingAt', 'duration'} (duration in minutes, or None).
        Returns None (not cached) when AniList is unavailable.
        """
        query = '''
        query ($id: Int, $before: Int) {
          Page(perPage: 5) {
            airingSchedules(mediaId: $id, airingAt_lesser: $before, sort: TIME_DESC) {
              episode
              airingAt
              media {
                duration
              }
            }
          }
        }
        '''
        try:
            result = client.request(self._BASE_URL, post={'query': query, 'variables': {'id': int(anilist_id), 'before': int(before)}}, jpost=True)
            schedules = json.loads(result)['data']['Page']['airingSchedules'] or []
        except Exception as e:
            control.log(f'AniList airing schedule fetch failed: {e}', 'warning')
            return None
        return [{'episode': x.get('episode'), 'airingAt': x.get('airingAt'), 'duration': (x.get('media') or {}).get('duration')}
                for x in schedules if x.get('episode') and x.get('airingAt')]

    @staticmethod
    def _next_airing_stale(item, now):
        """A cached "next airing episode" that has already aired, or was cached without its air time, is refetched."""
        nxt = item.get('nextAiringEpisode') or {}
        if nxt and 'airingAt' not in nxt:
            return True
        airing_at = nxt.get('airingAt')
        return isinstance(airing_at, int) and airing_at <= now

    def get_anilist_ratings_batch(self, mal_ids):
        """
        Get AniList ratings for multiple anime using MAL IDs in batch
        Fetches averageScore and meanScore from AniList API

        Args:
            mal_ids (list): List of MyAnimeList IDs (integers or strings)

        Returns:
            dict: Dictionary mapping MAL IDs to their AniList ratings
                  Format: {mal_id: {'anilist_score': score}}
                  Score is on 0-100 scale (e.g., 75 for 7.5/10)
        """
        if not mal_ids:
            return {}

        # Filter valid MAL IDs and convert to integers
        valid_mal_ids = []
        for mal_id in mal_ids:
            if mal_id and mal_id != 0:
                try:
                    valid_mal_ids.append(int(mal_id))
                except (ValueError, TypeError):
                    continue

        if not valid_mal_ids:
            return {}

        # AniList GraphQL query for ratings only
        query = '''
        query ($page: Int, $malIds: [Int], $type: MediaType) {
          Page(page: $page, perPage: 50) {
            pageInfo {
              hasNextPage
              total
            }
            media(idMal_in: $malIds, type: $type) {
              id
              idMal
              averageScore
              meanScore
            }
          }
        }
        '''

        ratings_map = {}
        page = 1

        try:
            while True:
                variables = {
                    "page": page,
                    "malIds": valid_mal_ids,
                    "type": "ANIME"
                }

                result = client.post(self._BASE_URL, json_data={'query': query, 'variables': variables})

                if not result:
                    break

                results = result.json()

                # Check for errors
                if "errors" in results:
                    control.log(f"AniList API error: {results['errors']}", "error")
                    break

                page_data = results.get('data', {}).get('Page', {})
                media_list = page_data.get('media', [])

                # Process each anime's rating
                for media in media_list:
                    mal_id = media.get('idMal')
                    if not mal_id:
                        continue

                    # AniList averageScore is already on 0-100 scale
                    avg_score = media.get('averageScore', 0)
                    mean_score = media.get('meanScore', 0)

                    # Use averageScore (community rating), fallback to meanScore if not available
                    score = avg_score if avg_score else mean_score

                    ratings_map[int(mal_id)] = {
                        'anilist_score': int(score) if score else 0
                    }

                # Check if there are more pages
                has_next = page_data.get('pageInfo', {}).get('hasNextPage', False)
                if not has_next:
                    break

                page += 1

            return ratings_map

        except Exception as e:
            control.log(f"Error fetching AniList ratings batch: {str(e)}", "error")
            return {}

    def get_banners_batch(self, mal_ids):
        """
        Get AniList banners for multiple anime using MAL IDs in batch
        Fetches bannerImage from AniList API

        Args:
            mal_ids (list): List of MyAnimeList IDs (integers or strings)

        Returns:
            dict: Dictionary mapping MAL IDs to their banner URLs
                  Format: {mal_id: 'banner_url'}
        """
        if not mal_ids:
            return {}

        # Filter valid MAL IDs and convert to integers
        valid_mal_ids = []
        for mal_id in mal_ids:
            if mal_id and mal_id != 0:
                try:
                    valid_mal_ids.append(int(mal_id))
                except (ValueError, TypeError):
                    continue

        if not valid_mal_ids:
            return {}

        # AniList GraphQL query for banners only
        query = '''
        query ($page: Int, $malIds: [Int], $type: MediaType) {
          Page(page: $page, perPage: 50) {
            pageInfo {
              hasNextPage
              total
            }
            media(idMal_in: $malIds, type: $type) {
              idMal
              bannerImage
            }
          }
        }
        '''

        banner_map = {}
        page = 1

        try:
            while True:
                variables = {
                    "page": page,
                    "malIds": valid_mal_ids,
                    "type": "ANIME"
                }

                result = client.post(self._BASE_URL, json_data={'query': query, 'variables': variables})

                if not result:
                    break

                results = result.json()

                # Check for errors
                if "errors" in results:
                    control.log(f"AniList API error: {results['errors']}", "error")
                    break

                page_data = results.get('data', {}).get('Page', {})
                media_list = page_data.get('media', [])

                # Process each anime's banner
                for media in media_list:
                    mal_id = media.get('idMal')
                    banner_url = media.get('bannerImage')

                    if mal_id and banner_url:
                        banner_map[int(mal_id)] = banner_url

                # Check if there are more pages
                has_next = page_data.get('pageInfo', {}).get('hasNextPage', False)
                if not has_next:
                    break

                page += 1

            return banner_map

        except Exception as e:
            control.log(f"Error fetching AniList banners batch: {str(e)}", "error")
            return {}

    def get_banner(self, mal_id):
        """
        Get AniList banner for a single anime using MAL ID

        Args:
            mal_id (int or str): MyAnimeList ID

        Returns:
            str: Banner URL or None if not found
        """
        if not mal_id:
            return None

        mal_id = control.safe_call(int, mal_id)
        if not mal_id:
            return None

        # AniList GraphQL query for single banner
        query = '''
        query ($malId: Int, $type: MediaType) {
          Media(idMal: $malId, type: $type) {
            bannerImage
          }
        }
        '''

        try:
            variables = {
                "malId": mal_id,
                "type": "ANIME"
            }

            result = client.post(self._BASE_URL, json_data={'query': query, 'variables': variables})

            if not result:
                return None

            results = result.json()

            # Check for errors
            if "errors" in results:
                control.log(f"AniList API error: {results['errors']}", "error")
                return None

            media = results.get('data', {}).get('Media', {})
            return media.get('bannerImage')

        except Exception as e:
            control.log(f"Error fetching AniList banner for MAL ID {mal_id}: {str(e)}", "error")
            return None

    def get_synopsis_by_mal_ids(self, mal_ids):
        """
        Get AniList synopsis text keyed by MAL ID in one batch request flow.

        Returns:
            dict: {mal_id: description}
        """
        if not mal_ids:
            return {}

        query = '''
        query ($page: Int, $malIds: [Int], $type: MediaType) {
          Page(page: $page, perPage: 50) {
            pageInfo {
              hasNextPage
            }
            media(idMal_in: $malIds, type: $type) {
              idMal
              description(asHtml: false)
            }
          }
        }
        '''

        synopsis_map = {}
        page = 1

        try:
            while True:
                variables = {
                    "page": page,
                    "malIds": mal_ids,
                    "type": "ANIME"
                }
                result = client.post(self._BASE_URL, json_data={'query': query, 'variables': variables})
                if not result:
                    break

                data = result.json()
                if "errors" in data:
                    control.log(f"AniList synopsis API error (MAL IDs): {data['errors']}", "warning")
                    break

                page_data = data.get('data', {}).get('Page', {})
                for media in page_data.get('media', []) or []:
                    mal_id = media.get('idMal')
                    desc = media.get('description')
                    if mal_id and desc:
                        synopsis_map[int(mal_id)] = desc

                if not page_data.get('pageInfo', {}).get('hasNextPage', False):
                    break
                page += 1
        except Exception as e:
            control.log(f"Error fetching AniList synopsis by MAL IDs: {str(e)}", "warning")

        return synopsis_map

# Convenience functions
def get_anilist_ratings_for_mal_ids(mal_ids):
    """
    Get AniList ratings for multiple MAL IDs

    Args:
        mal_ids (list): List of MyAnimeList IDs

    Returns:
        dict: Dictionary mapping MAL IDs to AniList ratings
    """
    anilist = Anilist()
    return anilist.get_anilist_ratings_batch(mal_ids)
