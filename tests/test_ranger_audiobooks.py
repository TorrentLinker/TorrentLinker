"""Ranger ranges audiobooks with the library's audiobook template (#271): Author/Title (Year)/
from the tags, an m4b named after the book and chapters numbered, with the same moves as music.
The tags are read by a fake: the files hold no real audio. Fake Torrent Clients only."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from tests.test_ranger import World
from tests.test_ranger_music import tag
from torrentlinker.audio_tags import AudioTags
from torrentlinker.auto_tidy import AutoTidy
from torrentlinker.domain import ContentKind, LibraryFolder, Torrent
from torrentlinker.organisation import DEFAULTS, example

BOOK = "Antoine.de.Saint-Exupery-Le.Petit.Prince-1943-M4B"


def chapter(**kw: object) -> AudioTags:
    base: dict[str, object] = dict(
        artist="Antoine de Saint-Exupéry", album="Le Petit Prince", title="Chapitre 1",
        year="1943", track=1, codec="AAC", bitrate=64,
    )  # fmt: skip
    return tag(**{**base, **kw})


class BookWorld(World):
    def __init__(self, tmp_path: Path, chapters: int = 0) -> None:
        super().__init__(tmp_path, None)
        self.books = self.root / "Livres audio"
        self.books.mkdir()
        self.libraries.append(LibraryFolder(self.books, kind=ContentKind.AUDIOBOOK))
        self.tags: dict[str, AudioTags] = {}
        folder = self.old / BOOK
        folder.mkdir(parents=True)
        if chapters:
            for n in range(1, chapters + 1):
                file = folder / f"{n:02} chapter.mp3"
                file.write_bytes(b"a" * (10 + n))
                self.tags[file.name] = chapter(title=f"Chapitre {n}", track=n)
        else:
            (folder / "book.m4b").write_bytes(b"a" * 50)
            self.tags["book.m4b"] = chapter(title="Le Petit Prince", track=0)
        (folder / "cover.jpg").write_bytes(b"j")
        self.board.tag_reader = lambda path: self.tags.get(path.name)

    def organise_books(self) -> None:
        self.organise()
        self.board.set_role(str(self.books), "lib", "audiobook")
        self.board.scan()

    def rows(self):
        return [
            {"top": i.path, "prov": str(self.old), "kind": i.kind}
            for i in self.board.items(str(self.old))
            if i.kind == "audiobook"
        ]


def test_the_default_template_is_author_then_book_with_its_year():
    assert DEFAULTS["audiobook"] == "{auteur}/{titre} ({année})/{piste} - {chapitre}"
    assert example(DEFAULTS["audiobook"], "audiobook") == (
        "Antoine de Saint-Exupéry / Le Petit Prince (1943) / 01 - Chapitre 1.mp3"
    )


def test_an_audiobook_is_an_item_of_its_own_in_an_audiobook_library(tmp_path):
    world = BookWorld(tmp_path)
    world.organise_books()
    [item] = [i for i in world.board.items(str(world.old)) if i.kind == "audiobook"]
    assert item.recognised and item.name == BOOK
    assert item.title == "Antoine de Saint-Exupéry - Le Petit Prince"
    assert "music" not in {i.kind for i in world.board.items(str(world.old))}


def test_an_m4b_is_named_after_its_book_in_its_authors_folder(tmp_path):
    world = BookWorld(tmp_path)
    world.organise_books()
    world.queue.enqueue("Ranger", "owner", world.rows())
    book = world.books / "Antoine de Saint-Exupéry" / "Le Petit Prince (1943)"
    assert (book / "Le Petit Prince.m4b").read_bytes() == b"a" * 50
    assert (book / "cover.jpg").exists()  # what is not audio follows the book
    assert not (world.old / BOOK).exists()
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "done", task["items"][0]


def test_chapters_are_numbered_and_never_get_a_disc_level(tmp_path):
    world = BookWorld(tmp_path, chapters=2)
    for name, disc in (("01 chapter.mp3", 1), ("02 chapter.mp3", 2)):
        world.tags[name] = replace(world.tags[name], disc=disc, discs=2)
    world.organise_books()
    world.queue.enqueue("Ranger", "owner", world.rows())
    book = world.books / "Antoine de Saint-Exupéry" / "Le Petit Prince (1943)"
    assert sorted(p.name for p in book.iterdir()) == [
        "01 - Chapitre 1.mp3", "02 - Chapitre 2.mp3", "cover.jpg",
    ]  # fmt: skip


def test_an_audiobook_is_never_a_music_item_even_beside_a_music_library(tmp_path):
    world = BookWorld(tmp_path)
    world.music = world.root / "Musique"
    world.music.mkdir()
    world.libraries.append(LibraryFolder(world.music, kind=ContentKind.MUSIC))
    world.organise()
    world.board.set_role(str(world.music), "lib", "music")
    world.board.set_role(str(world.books), "lib", "audiobook")
    world.board.scan()
    kinds = [i.kind for i in world.board.items(str(world.old)) if i.name == BOOK]
    assert kinds == ["audiobook"]
    world.queue.enqueue("Ranger", "owner", world.rows())
    assert list(world.music.iterdir()) == []
    assert (world.books / "Antoine de Saint-Exupéry").is_dir()


def test_auto_ranges_an_m4b_torrent_that_finishes_in_a_download_folder(tmp_path):
    world = BookWorld(tmp_path)
    downloads = world.root / "Downloads"
    downloads.mkdir()
    release = downloads / BOOK
    release.mkdir()
    (release / "book.m4b").write_bytes(b"a" * 50)
    world.board.download_folders = lambda: [downloads]
    world.organise_books()
    world.board.set_role(str(downloads), "prov")
    queued: list = []
    tidy = AutoTidy(world.data, lambda label, actor, rows: queued.append(rows))
    torrent = Torrent("b" * 40, BOOK, downloads, state="uploading", progress=0.4,
                      files={f"{BOOK}/book.m4b": 50})  # fmt: skip
    roots = world.board.auto_roots()
    tidy.tick("c", [torrent], roots)
    assert tidy.tick("c", [replace(torrent, progress=1.0)], roots) == ["queued"]
    assert queued[0][0]["kind"] == "audiobook"
    world.queue.enqueue("Ranger", "Rangement automatique", queued[0])
    book = world.books / "Antoine de Saint-Exupéry" / "Le Petit Prince (1943)"
    assert (book / "Le Petit Prince.m4b").exists()
