"""Browse indexed audiobook chapters and play them in the desktop media session."""

from __future__ import annotations

import threading
from collections import defaultdict

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTabBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from torrentlinker.gui.tasks import run_in_background


def audiobook_chapters(library, client, refresh, stop):
    if refresh:
        library.scan(client, stop, lambda _: None)
    offset = 0
    while not stop.is_set():
        page = library.listing(client, kind="audiobook", offset=offset, limit=200)
        yield from page["rows"]
        if not page["has_more"]:
            return
        offset = page["next_offset"]


def _resume_chapter(chapters):
    playable = [i for i, row in enumerate(chapters) if row.get("available", True)]
    if not playable:
        return None, False
    started = [i for i in playable if chapters[i].get("watched") or chapters[i].get("position")]
    if started:
        recent = max(started, key=lambda i: chapters[i].get("progress_updated") or 0)
        if not chapters[recent].get("watched"):
            return recent, True
        following = playable.index(recent) + 1
        for index in playable[following:] + playable[:following]:
            if not chapters[index].get("watched"):
                return index, True
    return playable[0], False


class AudiobookShelf(QWidget):
    play_requested = Signal(list, int)
    pause_requested = Signal()

    def __init__(self, load_audio):
        super().__init__()
        self.load_audio = load_audio
        self.generation = 0
        self._stop = threading.Event()
        self.books = {}
        self.views = QTabBar()
        self.views.setExpanding(False)
        for label in (self.tr("Books"), self.tr("Continue"), self.tr("Authors")):
            self.views.addTab(label)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText(self.tr("Find an audiobook…"))
        self.filter.setClearButtonEnabled(True)
        self.library = QTreeWidget()
        self.library.setHeaderHidden(True)
        self.library.setAccessibleName(self.tr("Audiobooks"))
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.play = QPushButton(self.tr("Play"))
        self.play.setEnabled(False)
        self.pause = QPushButton(self.tr("Pause"))
        self.refresh = QPushButton(self.tr("Refresh library"))
        actions = QHBoxLayout()
        for button in (self.play, self.pause, self.refresh):
            actions.addWidget(button)
        actions.addStretch()
        layout = QVBoxLayout(self)
        layout.addWidget(self.views)
        layout.addWidget(self.filter)
        layout.addWidget(self.library)
        layout.addLayout(actions)
        layout.addWidget(self.status)
        self.refresh.clicked.connect(lambda: self.reload(refresh=True))
        self.views.currentChanged.connect(self.render)
        self.filter.textChanged.connect(self.render)
        self.library.currentItemChanged.connect(self._selection)
        self.library.itemActivated.connect(self._play)
        self.play.clicked.connect(lambda: self._play(self.library.currentItem()))
        self.pause.clicked.connect(self.pause_requested)

    def stop(self):
        self.generation += 1
        self._stop.set()

    def reload(self, refresh=False):
        self.stop()
        generation = self.generation
        self._stop = threading.Event()
        self.status.setText(self.tr("Loading audiobooks…"))
        self.refresh.setEnabled(False)

        def loaded(rows):
            if generation != self.generation:
                return
            books = defaultdict(list)
            for row in rows:
                books[row.get("book_id") or row["id"]].append(row)
            for chapters in books.values():
                chapters.sort(key=lambda c: (c.get("track") or 0, c["title"].casefold(), c["id"]))
            self.books = books
            self.refresh.setEnabled(True)
            self.render()

        def failed(error):
            if generation == self.generation:
                self.books = {}
                self.render()
                self.status.setText(str(error))
                self.refresh.setEnabled(True)

        # Acquire the desktop service on the GUI thread; enumerate its pages off it.
        try:
            chapters = self.load_audio(refresh, self._stop)
        except Exception as error:
            failed(error)
            return
        run_in_background(lambda: list(chapters), loaded, failed)

    def render(self):
        query = self.filter.text().strip().casefold()
        view = self.views.currentIndex()
        self.library.clear()
        authors = {}
        for identifier, chapters in self.books.items():
            first = chapters[0]
            title = first.get("book") or first["title"]
            author = first.get("author") or self.tr("Unknown author")
            if query not in (title + " " + author).casefold() and not any(
                query in c["title"].casefold() for c in chapters
            ):
                continue
            resume, continuing = _resume_chapter(chapters)
            if view == 1 and not continuing:
                continue
            parent = self.library.invisibleRootItem()
            if view == 2:
                if author not in authors:
                    authors[author] = QTreeWidgetItem(parent, [author])
                    authors[author].setExpanded(True)
                parent = authors[author]
            label = self.tr("{0} · {1} · Chapter {2} of {3}").format(
                title, author, (resume or 0) + 1, len(chapters)
            )
            if resume is not None:
                position = int(chapters[resume].get("position") or 0)
                if position and continuing:
                    label += self.tr(" · Resume at {0}:{1:02d}").format(*divmod(position, 60))
            book = QTreeWidgetItem(parent, [label])
            if resume is None:
                book.setDisabled(True)
            else:
                book.setData(0, Qt.ItemDataRole.UserRole, (identifier, resume))
            for index, chapter in enumerate(chapters):
                item = QTreeWidgetItem(book, [chapter["title"]])
                if chapter.get("available", True):
                    item.setData(0, Qt.ItemDataRole.UserRole, (identifier, index))
                else:
                    item.setDisabled(True)
        self.library.invisibleRootItem().sortChildren(0, Qt.SortOrder.AscendingOrder)
        for author in authors.values():
            author.sortChildren(0, Qt.SortOrder.AscendingOrder)
        if self.library.topLevelItemCount():
            self.status.clear()
        elif self.books:
            self.status.setText(self.tr("No audiobooks found."))
        else:
            self.status.setText(
                self.tr("Add an Audiobooks Library Folder, then refresh the library.")
            )

    def _selection(self, item, _previous):
        self.play.setEnabled(bool(item and item.data(0, Qt.ItemDataRole.UserRole)))

    def _play(self, item, _column=0):
        selection = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if selection:
            identifier, index = selection
            chapters = self.books[identifier]
            ids = [row["id"] for row in chapters if row.get("available", True)]
            self.play_requested.emit(ids, ids.index(chapters[index]["id"]))
