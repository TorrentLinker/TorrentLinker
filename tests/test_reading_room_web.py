"""Owner access to a local book folder when no torrent client is connected."""

from io import BytesIO
from zipfile import ZipFile

import pytest
from PIL import Image

from tests.test_ebooks import make_epub
from tests.test_members_signin import member, server, sign_in  # noqa: F401
from tests.test_web_jobs import login
from torrentlinker.domain import ContentKind, LibraryFolder

BASE = "/api/reading-room/books"


@pytest.fixture
def shelf(server, tmp_path):  # noqa: F811
    app, browser = server
    root = tmp_path / "Shelves"
    root.mkdir()
    setup = app.state.agent_service.setup
    setup.settings.library_folders = [LibraryFolder(root, kind=ContentKind.EBOOK)]
    login(browser)
    return app, browser, root


def test_read_an_epub_from_an_owner_configured_shelf(shelf):
    app, browser, root = shelf
    make_epub(root / "First_book.epub")
    listed = browser.get(BASE)
    assert listed.status_code == 200
    (book,) = listed.json()["books"]
    assert book["title"] == "First book" and book["format"] == "epub"
    url = f"{BASE}/{book['id']}"
    details = browser.get(url).json()
    assert details["title"] == "A quiet library" and details["page_count"] == 2
    assert details["chapters"] == ["Chapter 1", "Chapter 2"]
    chapter = browser.get(url + "/pages/0")
    assert chapter.headers["content-type"].startswith("text/plain")
    assert "A room full of stories." in chapter.text and "<html>" not in chapter.text
    assert browser.get(url + "/pages/2").status_code == 404
    member(app)
    sign_in(browser, "lea")
    for path in (BASE, url, url + "/pages/0"):
        assert browser.get(path).status_code == 403


def test_a_book_cannot_escape_its_current_configured_shelf(shelf, tmp_path):
    app, browser, root = shelf
    outside = make_epub(tmp_path / "elsewhere.epub")
    path = make_epub(root / "allowed.epub")
    (root / "shortcut.epub").symlink_to(outside)
    (book,) = browser.get(BASE).json()["books"]
    url = f"{BASE}/{book['id']}"
    path.unlink()
    path.symlink_to(outside)
    assert browser.get(url).status_code == 404
    app.state.agent_service.setup.settings.library_folders = []
    assert browser.get(url + "/pages/0").status_code == 404


def test_comic_and_pdf_pages_are_images(shelf):
    _, browser, root = shelf
    red = Image.new("RGB", (18, 30), "red")
    png = BytesIO()
    red.save(png, "PNG")
    with ZipFile(root / "Album.cbz", "w") as archive:
        archive.writestr("1.png", png.getvalue())
        archive.writestr("2.png", b"<html>not an image</html>")
    red.save(root / "Pages.pdf", "PDF", save_all=True, append_images=[red])
    for book in browser.get(BASE).json()["books"]:
        url = f"{BASE}/{book['id']}"
        assert browser.get(url).json()["page_count"] == 2
        page = browser.get(url + "/pages/0")
        assert page.status_code == 200 and page.headers["content-type"] == "image/png"
        assert Image.open(BytesIO(page.content)).format == "PNG"
        if book["format"] == "cbz":
            assert browser.get(url + "/pages/1").status_code == 422
