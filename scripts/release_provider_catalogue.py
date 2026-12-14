"""Serve the case's metadata providers on their normal hostnames over sandbox TLS."""

import release_music_catalogue
import release_other_catalogues
import release_tmdb


class ProviderCatalogue(release_tmdb.Catalogue):
    route_names = release_tmdb.Catalogue.route_names | {
        "musicbrainz.artist.search",
        "musicbrainz.artist.lookup",
        "musicbrainz.release-group.search",
        "musicbrainz.release-group.lookup",
        "musicbrainz.release.lookup",
        "coverartarchive.front-250",
        "comicvine.volume",
        "tpdb.scene",
        "stashdb.findScene",
    }

    def __init__(self, data=None) -> None:
        super().__init__()
        self.music = {
            host: release_music_catalogue.Catalogue() for host in release_music_catalogue.HOSTS
        }
        self.other = {
            host: release_other_catalogues.Catalogue(data)
            for host in release_other_catalogues.HOSTS
        }

    def answer(self, method, target, headers, body=b""):
        host = headers.get("host", "").partition(":")[0].lower()
        if host in self.music:
            return self.music[host].answer(method, target, headers)
        if host in self.other:
            return self.other[host].answer(method, target, headers, body)
        if host in release_tmdb.HOSTS:
            return super().answer(method, target, headers, body)
        return release_tmdb.failure(404, 34, "Unknown catalogue hostname.")

    def set_mode(self, mode):
        host = mode.get("host")
        if host in self.music:
            self.music[host].set_mode(mode)
        elif host in self.other:
            self.other[host].set_mode(mode)
        elif host is None or host in release_tmdb.HOSTS:
            super().set_mode(mode)
        else:
            raise ValueError("Unknown catalogue hostname")

    def clear_mode(self):
        super().clear_mode()
        for provider in (*self.music.values(), *self.other.values()):
            provider.clear_mode()
