"""Owner feature choices shared by the desktop and web workspaces."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from torrentlinker.config import Settings

# Features that act on their own (move or trash files, add or remove torrents). A new one
# starts off on a fresh install and after an upgrade until the Owner turns it on.
ACTING = ("cross-seed", "files", "organisation", "ranger", "disks")
# Acting features that already ran before the switches existed. A settings file written before
# then keeps them on if some folder already has a role; a fresh install, an upgrade with no
# folder role, or an acting feature added later, starts off.
PREDATING_SWITCHES = ("files", "organisation", "ranger", "disks")
# An acting feature runs only while the one it builds on does: the Organisation board and
# Disques work on Fichiers, and Ranger (with Auto) files what the board points it at.
REQUIRES = {"organisation": "files", "disks": "files", "ranger": "organisation"}
PAGES = ("zen", "search", "upload", "feeds", "media", "assistant", "community", "profile")
FEATURES = (*ACTING, *PAGES)
PAGE_FEATURE = {
    "reading": "media",
    "member-assistant": "assistant",
    "member-search": "search",
}


def chosen(settings: Settings, feature: str) -> bool:
    """The Owner's own saved choice, whatever the features it builds on."""
    if feature == "cross-seed":
        return settings.cross_seed.enabled
    return settings.feature_choices.get(feature, feature not in ACTING)


def chain(feature: str) -> Iterator[str]:
    while feature:
        yield feature
        feature = REQUIRES.get(feature, "")


def descendants(feature: str) -> list[str]:
    return [name for name in ACTING if name != feature and feature in chain(name)]


def locked(feature: str, forced: frozenset[str] = frozenset()) -> bool:
    return any(name in forced for name in chain(feature))


def enabled(settings: Settings, feature: str, forced: frozenset[str] = frozenset()) -> bool:
    return not locked(feature, forced) and all(chosen(settings, name) for name in chain(feature))


def choose(settings: Settings, feature: str, value: bool) -> None:
    if feature not in FEATURES:
        raise ValueError("Unknown feature.")
    if type(value) is not bool:
        raise ValueError("Choose on or off.")
    if feature == "cross-seed":
        settings.cross_seed.enabled = value
    else:
        settings.feature_choices[feature] = value


def pages(
    settings: Settings, names: Iterable[str], forced: frozenset[str] = frozenset()
) -> list[str]:
    return [name for name in names if enabled(settings, PAGE_FEATURE.get(name, name), forced)]


class Activity:
    """Let an owner switch an acting feature off after its in-flight operations finish."""

    def __init__(self, enabled: Callable[[], bool]):
        self.enabled = enabled
        self.condition = threading.Condition()
        self.active = 0
        self.changing = False

    @contextmanager
    def operation(self) -> Iterator[bool]:
        with self.condition:
            allowed = self.enabled() and not self.changing
            if allowed:
                self.active += 1
        try:
            yield allowed
        finally:
            if allowed:
                with self.condition:
                    self.active -= 1
                    self.condition.notify_all()

    @contextmanager
    def change(self) -> Iterator[None]:
        with self.condition:
            self.condition.wait_for(lambda: not self.changing)
            self.changing = True
            self.condition.wait_for(lambda: not self.active)
        try:
            yield
        finally:
            with self.condition:
                self.changing = False
                self.condition.notify_all()
