from resources.lib.ui.BrowserBase import BrowserBase


class Sources(BrowserBase):
    def get_sources(self, query, mal_id, episode, status, media_type, season=None, part=None, hints=None):
        return {'cached': [], 'uncached': []}
