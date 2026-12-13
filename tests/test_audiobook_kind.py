"""The Audiobooks Content Kind (#271) wherever the kinds are listed."""

from __future__ import annotations

from pathlib import Path

from torrentlinker.crossseed import kind_of
from torrentlinker.domain import ContentKind, LocalItem
from torrentlinker.item_detection import CONTENT, is_content
from torrentlinker.queries import default_categories
from torrentlinker.upload import DEFAULT_CATEGORIES


def test_audiobook_is_a_content_kind_of_its_own():
    assert ContentKind("audiobook") is ContentKind.AUDIOBOOK != ContentKind.EBOOK
    assert ContentKind.AUDIOBOOK != ContentKind.MUSIC


def test_c411s_audiobook_category_is_not_music():
    caps = {3010: "MP3", 3030: "Audiobook", 3040: "Lossless", 7020: "EPUB"}
    found = default_categories(caps)
    assert found[ContentKind.AUDIOBOOK] == [3030]
    assert found[ContentKind.MUSIC] == [3010, 3040] and found[ContentKind.EBOOK] == [7020]


def test_a_library_folder_of_audiobooks_holds_m4b_and_chapters_not_epubs():
    assert ".m4b" in CONTENT[ContentKind.AUDIOBOOK] and ".mp3" in CONTENT[ContentKind.AUDIOBOOK]
    assert is_content(Path("Book.m4b"), ContentKind.AUDIOBOOK)
    assert not is_content(Path("Book.epub"), ContentKind.AUDIOBOOK)
    assert not is_content(Path("Book.m4b"), ContentKind.MUSIC)  # music never holds an m4b


def test_a_torrent_of_an_m4b_is_an_audiobook_for_a_search_not_music():
    book = LocalItem(Path("/x/Book"), {"Book/Book.m4b": 10})
    album = LocalItem(Path("/x/Album"), {"Album/01.flac": 10})
    assert kind_of(book) is ContentKind.AUDIOBOOK and kind_of(album) is ContentKind.MUSIC


def test_an_audiobook_uploads_among_the_ebooks():
    assert DEFAULT_CATEGORIES[ContentKind.AUDIOBOOK] == DEFAULT_CATEGORIES[ContentKind.EBOOK]
