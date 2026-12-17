"""Clean a log text before it leaves the app (ADR-0038).

`clean` turns a text into segments. A secret becomes a visible marker («clé retirée»), and
the segment carries only the marker, never the removed value. A path keeps its last component,
an IP address, an e-mail address, a credential, a passkey and a token go. Titles (the names of
films, series and releases) stay readable but are flagged, so the owner may strike them.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Iterable

Segment = dict[str, str]
Span = tuple[int, int, str] | None

LABELS = {
    "fr": {
        "secret": "secret retiré",
        "apikey": "clé retirée",
        "passkey": "passkey retiré",
        "password": "mot de passe retiré",
        "token": "jeton retiré",
        "credentials": "identifiants retirés",
        "email": "e-mail retiré",
        "ip": "IP retirée",
        "path": "chemin raccourci",
        "title": "titre retiré",
    },
    "en": {
        "secret": "secret removed",
        "apikey": "key removed",
        "passkey": "passkey removed",
        "password": "password removed",
        "token": "token removed",
        "credentials": "credentials removed",
        "email": "e-mail removed",
        "ip": "IP removed",
        "path": "path shortened",
        "title": "title removed",
    },
}


def label(key: str, language: str = "fr") -> str:
    return "«" + LABELS.get(language, LABELS["fr"])[key] + "»"


def _group(name: str, key: str) -> Callable[[re.Match[str]], Span]:
    def span(match: re.Match[str]) -> Span:
        return (match.start(name), match.end(name), key) if match.group(name) else None

    return span


VALUE = r"[^\s\"'&,;)\]}<>]+"
EXEMPT_ROUTES = {"api", "static", "documentation", "mcp", "join", "healthz", "assets"}


def _posix_path(match: re.Match[str]) -> Span:
    """The folders of a path, not its file name. A route of the app is not a path."""
    full = match.group("p")
    parts = full.split("/")[1:]
    if len(parts) < 2 or parts[0] in EXEMPT_ROUTES:
        return None
    return (match.start("p"), match.start("p") + len(full) - len(parts[-1]) - 1, "path")


def _windows_path(match: re.Match[str]) -> Span:
    full = match.group("p")
    cut = max(full.rfind("\\"), full.rfind("/"))
    if cut <= 2:  # "C:\" alone, or a single name under the drive
        return None
    return (match.start("p"), match.start("p") + cut, "path")


def _ipv4(match: re.Match[str]) -> Span:
    try:
        ipaddress.IPv4Address(match.group("s"))
    except ValueError:
        return None
    return (match.start("s"), match.end("s"), "ip")


def _ipv6(match: re.Match[str]) -> Span:
    text = match.group("s")
    if text.count(":") < 2:
        return None
    try:
        ipaddress.IPv6Address(text.split("%", 1)[0])
    except ValueError:
        return None
    return (match.start("s"), match.end("s"), "ip")


RULES: list[tuple[re.Pattern[str], Callable[[re.Match[str]], Span]]] = [
    # user:password@host in any URL
    (
        re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*://)(?P<s>[^\s/:@]+(?::[^\s/@]*)?)@"),
        _group("s", "credentials"),
    ),
    # the Torznab API key and its cousins, in a URL or a header
    (
        re.compile(
            r"(?i)(?:api[_-]?key|x-api-key)[\"']?\s*[=:]\s*[\"']?(?P<s>" + VALUE + ")",
        ),
        _group("s", "apikey"),
    ),
    # a tracker's announce URL: the passkey is the path or a query value
    (
        re.compile(r"/announce/(?P<s>[A-Za-z0-9_\-]{12,})"),
        _group("s", "passkey"),
    ),
    (
        re.compile(r"/(?P<s>[A-Za-z0-9]{20,})/announce\b"),
        _group("s", "passkey"),
    ),
    (
        re.compile(
            r"(?i)[?&;\s](?:passkey|pass_key|rsskey|torrent_pass|authkey|auth_key|pid)=(?P<s>"
            + r"[A-Za-z0-9_\-]{16,})"
        ),
        _group("s", "passkey"),
    ),
    (
        re.compile(
            r"(?i)(?:passkey|pass_key|rsskey|torrent_pass|authkey|auth_key)[\"']?\s*[=:]\s*[\"']?"
            r"(?P<s>" + VALUE + ")"
        ),
        _group("s", "passkey"),
    ),
    # a bare token of 32 or more hex digits: a passkey pasted anywhere. A 40-digit info hash is
    # public and what a torrent is told by, so it stays.
    (
        re.compile(r"(?<![\w/=.\-])(?P<s>[0-9a-fA-F]{32,})(?![\w])"),
        lambda m: None if len(m.group("s")) == 40 else (m.start("s"), m.end("s"), "passkey"),
    ),
    # Authorization, Cookie and the like: the whole rest of the line is the secret
    (
        re.compile(r"(?i)\b(?:proxy-)?authorization[\"']?\s*[=:]\s*[\"']?(?P<s>[^\r\n\"']+)"),
        _group("s", "token"),
    ),
    (
        re.compile(r"(?i)\b(?:set-)?cookie[\"']?\s*:\s*(?P<s>[^\r\n]+)"),
        _group("s", "token"),
    ),
    (
        re.compile(r"(?i)\bbearer\s+(?P<s>[A-Za-z0-9._~+/=\-]{6,})"),
        _group("s", "token"),
    ),
    (
        re.compile(r"(?i)\bbasic\s+(?P<s>[A-Za-z0-9+/=]{8,})"),
        _group("s", "token"),
    ),
    (
        re.compile(
            r"(?i)\b(?:access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|"
            r"x-auth-token|client[_-]?secret|secret|token|tl_session|sid|phpsessid|sessionid)"
            r"[\"']?\s*[=:]\s*[\"']?(?P<s>[A-Za-z0-9._~+/%\-]{6,})"
        ),
        _group("s", "token"),
    ),
    (
        re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"),
        lambda m: (m.start(), m.end(), "token"),
    ),
    # a password: in a query or JSON, after --password, or quoted after the word
    (
        re.compile(r"(?i)(?:password|passwd|pwd)[\"']?\s*[=:]\s*[\"']?(?P<s>" + VALUE + ")"),
        _group("s", "password"),
    ),
    (
        re.compile(r"(?i)--(?:password|passwd)[= ]+(?P<s>[^\s\"']+)"),
        _group("s", "password"),
    ),
    (
        re.compile(r"(?i)\bpass(?:word|wd)\s+(?:is\s+|was\s+)?[\"'](?P<s>[^\"']+)[\"']"),
        _group("s", "password"),
    ),
    (
        re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+"),
        lambda m: (m.start(), m.end(), "email"),
    ),
    # paths: Windows, then a path under the home folder, then POSIX
    (
        re.compile(
            r"(?<![A-Za-z0-9])(?P<p>(?:[A-Za-z]:|\\\\[^\s\\/\"'<>|*?:]+)(?:\\{1,2}[^\s\\/\"'<>|*?:]+)+)"
        ),
        _windows_path,
    ),
    (
        re.compile(r"(?<![\w.\-/:])(?P<p>~(?:/[^\s/\"'<>|*?:;,()\[\]{}=&]+)+)"),
        _posix_path,
    ),
    (
        re.compile(r"(?<![\w.\-/:~])(?P<p>(?:/[^\s/\"'<>|*?:;,()\[\]{}=&]+){2,})"),
        _posix_path,
    ),
    (
        re.compile(
            r"(?<![\w:.\]])\[?(?P<s>(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?:%[\w.\-]+)?(?:\.\d{1,3}){0,3})\]?"
        ),
        _ipv6,
    ),
    (
        re.compile(r"(?<![\w.])(?P<s>\d{1,3}(?:\.\d{1,3}){3})(?![\w]|\.\d)"),
        _ipv4,
    ),
]


def _split(text: str, rule: tuple[re.Pattern[str], Callable[[re.Match[str]], Span]], language: str):
    pattern, find = rule
    out: list[Segment] = []
    last = 0
    for match in pattern.finditer(text):
        span = find(match)
        if span is None or span[0] < last:
            continue
        start, end, key = span
        out.append({"t": "text", "v": text[last:start]})
        out.append({"t": "rep", "v": label(key, language), "key": key})
        last = end
    out.append({"t": "text", "v": text[last:]})
    return [s for s in out if s["t"] != "text" or s["v"]]


def mark_secrets(segments: list[Segment], secrets: Iterable[str], language: str) -> list[Segment]:
    """Remove the values the app itself holds (its saved passwords and keys) wherever they are."""
    known = sorted({s for s in secrets if s and len(s) >= 6}, key=len, reverse=True)
    if not known:
        return segments
    pattern = re.compile("|".join(re.escape(s) for s in known))
    out: list[Segment] = []
    for seg in segments:
        if seg["t"] != "text":
            out.append(seg)
            continue
        last = 0
        for match in pattern.finditer(seg["v"]):
            out.append({"t": "text", "v": seg["v"][last : match.start()]})
            out.append({"t": "rep", "v": label("secret", language), "key": "secret"})
            last = match.end()
        out.append({"t": "text", "v": seg["v"][last:]})
    return [s for s in out if s["t"] != "text" or s["v"]]


RELEASE = r"\b[A-Za-z0-9]+(?:\.[A-Za-z0-9]+){4,}-[A-Za-z0-9]+"


def mark_titles(segments: list[Segment], titles: Iterable[str]) -> list[Segment]:
    """Flag release names and the known film and series titles that occur in the text."""
    text = "\n".join(s["v"] for s in segments if s["t"] == "text")
    present = sorted({t for t in titles if len(t) >= 3 and t in text}, key=len, reverse=True)
    parts = [RELEASE] + [re.escape(t) + r"(?: \(\d{4}\))?" for t in present]
    pattern = re.compile("(" + "|".join(parts) + ")")
    out: list[Segment] = []
    for seg in segments:
        if seg["t"] != "text":
            out.append(seg)
            continue
        last = 0
        for match in pattern.finditer(seg["v"]):
            if match.start() > last:
                out.append({"t": "text", "v": seg["v"][last : match.start()]})
            out.append({"t": "title", "v": match.group(0)})
            last = match.end()
        if last < len(seg["v"]):
            out.append({"t": "text", "v": seg["v"][last:]})
    return out


def clean(
    text: str,
    *,
    language: str = "fr",
    titles: Iterable[str] = (),
    secrets: Iterable[str] = (),
) -> list[Segment]:
    segments: list[Segment] = [{"t": "text", "v": text}] if text else []
    for rule in RULES:
        out: list[Segment] = []
        for seg in segments:
            if seg["t"] == "text":
                out.extend(_split(seg["v"], rule, language))
            else:
                out.append(seg)
        segments = out
    # What the app itself holds, wherever the patterns above did not find it.
    return mark_titles(mark_secrets(segments, secrets, language), titles)


def flat(segments: Iterable[Segment], *, no_titles: bool = False, language: str = "fr") -> str:
    """The plain text of segments, as it is shown and exported."""
    return "".join(
        label("title", language) if s["t"] == "title" and no_titles else s["v"] for s in segments
    )
