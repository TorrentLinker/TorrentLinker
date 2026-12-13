"""Newznab releases keep each follow's usual identity and download safeguards."""

import pytest

from tests.test_follows import world  # noqa: F401
from tests.test_follows_adult import NAME, SCENE, xxx  # noqa: F401
from tests.test_follows_books import LIVRE, shelf  # noqa: F401
from tests.test_follows_comics import VOLUME, shop  # noqa: F401
from tests.test_follows_music import GROUP, songs  # noqa: F401
from tests.test_usenet_releases import nzb_item, sab, usenet_world  # noqa: F401


@pytest.mark.parametrize(
    ("kind", "fixture", "follow", "name", "category", "attr", "identity"),
    [
        (
            "music",
            "songs",
            {"group_mbid": GROUP},
            "Daft.Punk.Discovery.2001.FLAC",
            3040,
            "musicbrainzReleaseGroupId",
            GROUP,
        ),
        ("books", "shelf", {"isbn": LIVRE}, "Auteur.Le.livre.2001.EPUB", 7020, "isbn13", LIVRE),
        (
            "comics",
            "shop",
            {"comicvine": VOLUME, "existing": True},
            "Saga 003 (2012).CBZ",
            7030,
            "comicvine_volume",
            VOLUME,
        ),
        ("adult", "xxx", {"stash": SCENE}, NAME, 6010, "stashdb", SCENE),
    ],
)
@pytest.mark.usefixtures("usenet_world")
def test_verified_newznab_release_is_reviewable_and_sent_through_the_chosen_follow(
    request, kind, fixture, follow, name, category, attr, identity
):
    w = request.getfixturevalue(fixture)
    item = nzb_item(name, url="https://nebula.example/file?h=nzb", category=category)
    w.indexers.items["nebula.example"] = [
        item.replace("</item>", f'<newznab:attr name="{attr}" value="{identity}"/></item>')
    ]
    made = w.browser.post(f"/api/follows/{kind}", json=follow)
    assert made.is_success, made.text
    url = f"/api/follows/{kind}/{made.json()['id']}"
    found = w.browser.post(url + "/search", json={})
    assert found.is_success, found.text
    (target,) = found.json()["targets"]
    assert target["release"]["protocol"] == "usenet"
    assert target["release"]["verified"] is True
    assert not w.sab.added
    sent = w.browser.post(url + "/validate", json={"target": target["target"]})
    assert sent.is_success, sent.text
    assert len(sent.json()["sent"]) == 1
    assert len(w.sab.added) == 1 and not w.client.downloads
    w.follows.tick()
    assert len(w.sab.added) == 1


@pytest.mark.usefixtures("usenet_world")
def test_a_migrated_uncertain_album_does_not_hold_other_albums_of_the_artist(request):
    from tests.test_follows import limits, until
    from tests.test_follows_music import ARTIST, NEW_GROUP, follow_music
    from torrentlinker.feed_control import FeedControl

    w = request.getfixturevalue("songs")
    limits(w, daily_torrents=10, reserve_gb=0)
    name = "Daft.Punk.Discovery.2001.FLAC"
    nzb = nzb_item(name, url="https://nebula.example/file?h=nzb", category=3040)
    w.indexers.items["nebula.example"] = [
        nzb.replace(
            "</item>",
            (
                f'<newznab:attr name="musicbrainzReleaseGroupId" value="{GROUP}"/>'
                f'<newznab:attr name="musicbrainzArtistId" value="{ARTIST}"/></item>'
            ),
        )
    ]
    made = follow_music(w, artist_mbid=ARTIST, existing=True)
    identifier = made["id"]
    found = w.follows.music.search_now(identifier)
    assert [t["target"] for t in found["targets"]] == [GROUP]
    w.sab.drop_add_reply = True
    failed = w.browser.post(f"/api/follows/music/{identifier}/validate", json={"target": GROUP})
    assert failed.status_code == 400
    assert len(w.sab.added) == 1

    # Older installs kept the release-specific intent but no target information.
    with w.service.access.lock, w.service.access.db:
        w.service.access.db.execute("DROP TABLE IF EXISTS usenet_follow_units")
    restarted = FeedControl(w.service)
    try:
        restarted.follows.clock = w.clock
        restarted.follows.music.client = lambda: w.mb
        w.indexers.items["nebula.example"] = []
        w.sab.drop_add_reply = False
        w.music.flac()
        second = w.music.add(
            "Daft.Punk.Random.Access.Memories.FLAC", group=NEW_GROUP, album="Random Access Memories"
        )
        restarted.follows.music.update(identifier, {"auto": True})
        found = restarted.follows.music.search_now(identifier)
        assert [row["hash"] for row in found["sent"]] == [second]
        assert [row["target"] for row in found["targets"]] == [GROUP]
        until(lambda: w.client.downloads == [second])
        assert len(w.sab.added) == 1
    finally:
        restarted.close()
