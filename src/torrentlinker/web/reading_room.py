"""Owner-only reading of books in the configured local ebook folders."""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from threading import Lock
from typing import BinaryIO
from xml.etree.ElementTree import ParseError

from fastapi import FastAPI, HTTPException, Response
from PIL import Image

from torrentlinker.archives import ArchiveError
from torrentlinker.ebooks import (
    Book,
    BookError,
    ComicBook,
    EpubBook,
    book_categories,
    book_roots,
    discover_books,
)


@contextmanager
def _open_book(path: Path):
    """Anchor directory traversal and decoding to open descriptors throughout the request."""
    if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        directory = os.open(path.anchor, directory_flags)
        try:
            for part in path.parts[1:-1]:
                child = os.open(part, directory_flags, dir_fd=directory)
                os.close(directory)
                directory = child
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(path.name, flags, dir_fd=directory)
        finally:
            os.close(directory)
    else:
        # Windows has no openat. Match the opened handle to the regular file
        # checked before opening, then check its whole path again.
        if path.resolve(strict=True) != path:
            raise FileNotFoundError
        expected = path.lstat()
        if not stat.S_ISREG(expected.st_mode):
            raise FileNotFoundError
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            if path.resolve(strict=True) != path or not os.path.samestat(expected, os.fstat(fd)):
                raise FileNotFoundError
        except BaseException:
            os.close(fd)
            raise
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise FileNotFoundError
        yield source


class _ChapterText(HTMLParser):
    """Keep reading order and paragraph breaks. No supplied markup reaches the browser."""

    hidden = {"head", "script", "style", "svg", "math", "template", "iframe", "object"}
    blocks = {"p", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "div", "tr", "blockquote"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden:
            self.skip.append(tag)
        elif not self.skip and tag in self.blocks:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.skip and self.skip[-1] == tag:
            self.skip.pop()
        elif not self.skip and tag in self.blocks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def _chapter(source: bytes) -> Response:
    parser = _ChapterText()
    codec = "utf-16" if source.startswith((b"\xfe\xff", b"\xff\xfe")) else "utf-8-sig"
    parser.feed(source.decode(codec, errors="replace"))
    parser.close()
    lines = (line.strip() for line in "".join(parser.parts).splitlines())
    return Response("\n\n".join(filter(None, lines)), media_type="text/plain")


def _png(data: bytes) -> Response:
    with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "GIF", "BMP", "WEBP"]) as image:
        if image.width * image.height > 32_000_000:
            raise BookError("Comic page is too large.")
        image.thumbnail((2200, 2200))
        output = io.BytesIO()
        image.convert("RGB").save(output, "PNG")
    return Response(output.getvalue(), media_type="image/png")


def _pdf(source: BinaryIO, *args: str) -> bytes:
    source.seek(0)
    try:
        process = subprocess.run(
            args,
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as error:
        raise HTTPException(503, "Install Poppler to read PDF pages.") from error
    if process.returncode:
        raise BookError("Unreadable PDF.")
    return process.stdout


@contextmanager
def _comic(path: Path, source: BinaryIO):
    if zipfile.is_zipfile(source):
        yield ComicBook(path, source)
        return
    if path.suffix.lower() != ".cbr":
        raise BookError("Invalid comic archive.")
    # RAR tools must open a path. Give them a private copy of the already
    # opened regular file, so a filesystem rename cannot change what they read.
    with tempfile.TemporaryDirectory(prefix="tl-comic-") as directory:
        copy = Path(directory) / "comic.cbr"
        source.seek(0)
        with copy.open("wb") as target:
            shutil.copyfileobj(source, target)
        yield ComicBook(copy)


def _check_page(index: int, count: int) -> None:
    if not 0 <= index < count:
        raise HTTPException(404, "Page not found.")


def _read(book: Book, source: BinaryIO, index: int | None):
    kind = book.path.suffix.lower()[1:]
    title = book.title
    chapters: list[str] = []
    if kind == "epub":
        epub = EpubBook(book.path, source)
        title = epub.title
        chapters = [chapter.title for chapter in epub.chapters]
        count = len(chapters)
        if index is not None:
            _check_page(index, count)
            return _chapter(epub.read(epub.chapters[index].name))
    elif kind == "pdf":
        info = _pdf(source, "pdfinfo", "-")
        pages = re.search(rb"^Pages:\s*([0-9]+)\s*$", info, re.MULTILINE)
        if not pages:
            raise BookError("Unreadable PDF.")
        count = int(pages[1])
        if index is not None:
            _check_page(index, count)
            page = str(index + 1)
            data = _pdf(
                source,
                "pdftocairo",
                "-png",
                "-singlefile",
                "-scale-to",
                "1800",
                "-f",
                page,
                "-l",
                page,
                "-",
                "-",
            )
            return Response(data, media_type="image/png")
    else:
        with _comic(book.path, source) as comic:
            count = len(comic.pages)
            if index is not None:
                _check_page(index, count)
                return _png(comic.read(comic.pages[index]))
    return {"title": title, "format": kind, "page_count": count, "chapters": chapters}


def reading_room_routes(app: FastAPI, setup) -> None:
    books: dict[str, Book] = {}
    lock = Lock()

    def roots() -> tuple[Path, ...]:
        with setup.lock:
            return tuple(path.absolute() for path in book_roots(setup.settings))

    @app.get("/api/reading-room/books")
    def listing():
        with setup.lock:
            categories = book_categories(setup.settings)
        shelf = discover_books(roots(), categories=categories, skip_symlinks=True)
        found = {hashlib.sha256(os.fsencode(book.path)).hexdigest(): book for book in shelf.books}
        with lock:
            books.clear()
            books.update(found)
        return {
            "unavailable": shelf.unavailable,
            "books": [
                {
                    "id": key,
                    "title": book.title,
                    "format": book.path.suffix.lower()[1:],
                    "category": book.category,
                }
                for key, book in found.items()
            ],
        }

    def read(identifier: str, index: int | None):
        with lock:
            book = books.get(identifier)
        if book is None or not any(book.path.is_relative_to(root) for root in roots()):
            raise HTTPException(404, "Book not found.")
        try:
            with _open_book(book.path) as source:
                try:
                    return _read(book, source, index)
                except (
                    BookError,
                    ArchiveError,
                    ParseError,
                    zipfile.BadZipFile,
                    RuntimeError,
                    OSError,
                    ValueError,
                    Image.DecompressionBombError,
                    subprocess.TimeoutExpired,
                ) as error:
                    raise HTTPException(422, "Unable to read this book.") from error
        except OSError as error:
            raise HTTPException(404, "Book not found.") from error

    @app.get("/api/reading-room/books/{identifier}")
    def details(identifier: str):
        return read(identifier, None)

    @app.get("/api/reading-room/books/{identifier}/pages/{index}")
    def page(identifier: str, index: int):
        return read(identifier, index)
