"""Reads mykadri.ai: category listings, genres, search and player data.

A direct port of the Android app's Site.java.  The site is scraped (there is no
public API), so the regular expressions mirror the markup the Android client
expects.  Comments in the HTML are dropped first because the site keeps old,
stale cards inside them.
"""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from urllib.parse import quote, urljoin

from . import networking

BASE_URL = "https://mykadri.ai"
OLD_BASE_URL = "https://mykadri.tv"
EPISODE_API_URL = BASE_URL + "/engine/plugins/jwp-fields/api/episode.php"

HEAD_BYTES = 48 * 1024
FILTER_SUFFIX = "/sort=date/order=desc/"
ALL_PREFIX = "ყველა"
GEORGIAN_LABEL = "ქართ"
LANGUAGES = ("geo", "rus", "eng")

COMMENT = re.compile(r"<!--.*?-->", re.S)
CARD = re.compile(
    r'<a class="card-info" href="([^"]+)"[^>]*>\s*<h3 class="card-primary-title">(.*?)</h3>',
    re.S,
)
CARD_BLOCK = re.compile(r'<article class="card poster-card">(.*?)</article>', re.S)
SRCSET = re.compile(r'srcset="([^"]+)"')
IMG_SRC = re.compile(r'<img\s[^>]*?src="([^"]+)"')
CARD_YEAR = re.compile(r'card-poster-year">([^<]*)<')
CARD_RATING = re.compile(r'card-poster-rating">([^<]*)<')
META_DESCRIPTION = re.compile(r'<meta name="description" content="([^"]*)"')
OG_IMAGE = re.compile(r'<meta property="og:image" content="([^"]+)"')
POSTER_IMG = re.compile(r'class="fullstory-poster">.*?<img\s[^>]*?src="([^"]+)"', re.S)
GENRES = re.compile(r'"genre"\s*:\s*"([^"]*)"')
# Older pages used movie-geo/series-geo; the current site uses dubleaudio for
# films and series-geo/series-rus/series-eng for shows.
PANEL = re.compile(r'language-player-panel"\s+data-player-id="([^"]+)"')
MOVIE_JSON = re.compile(r"\bmovie:\s*\[")
SERIES_JSON = re.compile(r"\bplaylist:\s*\{")
# New pages hide streams behind a token, resolved by the player through a POST endpoint.
LAZY_TOKEN = re.compile(r'"_lazy(?:Movie|Episode)"\s*:\s*"([^"]+)"')
GENRE_SELECT = re.compile(r'<select name="cat"[^>]*>(.*?)</select>', re.S)
GENRE_OPTION = re.compile(r'<option value="([^"]+)">([^<]*)</option>')

_SESSION = networking.new_session()


@dataclass(frozen=True)
class Title:
    name: str
    url: str
    poster: str | None = None
    year: str | None = None
    rating: str | None = None

    def to_json(self) -> dict:
        return {"n": self.name, "u": self.url, "p": self.poster, "y": self.year, "r": self.rating}

    @classmethod
    def from_json(cls, value: dict) -> "Title":
        return cls(
            value.get("n", ""),
            value.get("u", ""),
            value.get("p"),
            value.get("y"),
            value.get("r"),
        )


@dataclass(frozen=True)
class Episode:
    title: str
    url: str


@dataclass
class Season:
    name: str
    episodes: list[Episode] = field(default_factory=list)


@dataclass(frozen=True)
class Genre:
    name: str
    url: str


@dataclass
class Item:
    movie_url: str | None = None
    seasons: list[Season] = field(default_factory=list)


@dataclass(frozen=True)
class Details:
    description: str = ""
    poster: str | None = None
    genres: str = ""


def _plain(value: str) -> str:
    return html.unescape(value).strip()


def _canonical_url(url: str) -> str:
    """Links saved before the domain move still work."""
    if url.startswith(OLD_BASE_URL):
        return BASE_URL + url[len(OLD_BASE_URL):]
    return url


def _first(pattern: re.Pattern, text: str) -> str | None:
    match = pattern.search(text)
    if not match:
        return None
    value = match.group(1).strip()
    return value or None


def _poster_url(block: str) -> str | None:
    """The first candidate in srcset, or the plain src when srcset is absent."""
    srcset = _first(SRCSET, block)
    if srcset:
        first = srcset.split(",", 1)[0].strip().split(" ", 1)[0]
        if first:
            return first
    return _first(IMG_SRC, block)


def fetch(url: str) -> str:
    response = networking.get(_SESSION, _canonical_url(url))
    if not response.ok:
        raise OSError(f"HTTP {response.status_code}")
    return response.text


def fetch_bytes(url: str) -> bytes:
    response = networking.get(_SESSION, _canonical_url(url))
    if not response.ok:
        raise OSError(f"HTTP {response.status_code}")
    return response.content


def fetch_details(url: str) -> Details:
    """Only the beginning of a title page is needed for synopsis/poster/genres."""
    response = networking.get(_SESSION, _canonical_url(url), stream=True)
    if not response.ok:
        raise OSError(f"HTTP {response.status_code}")
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_content(8192):
        chunks.append(chunk)
        size += len(chunk)
        if size >= HEAD_BYTES:
            break
    response.close()
    head = b"".join(chunks)[:HEAD_BYTES].decode("utf-8", errors="replace")

    description = _first(META_DESCRIPTION, head)
    if description:
        description = _plain(description)
    poster = _first(POSTER_IMG, head)
    if poster is None:
        poster = _first(OG_IMAGE, head)
        if poster:
            poster = poster.replace("/w1280/", "/w342/")
    return Details(
        description or "",
        urljoin(_canonical_url(url), poster) if poster else None,
        _first(GENRES, head) or "",
    )


def parse_genres(html_text: str) -> list[Genre]:
    select = GENRE_SELECT.search(COMMENT.sub("", html_text))
    if not select:
        return []
    genres: list[Genre] = []
    for value, label in GENRE_OPTION.findall(select.group(1)):
        name = _plain(label)
        if name.startswith(ALL_PREFIX):
            continue
        url = BASE_URL + value if value.startswith("/") else f"{BASE_URL}/f/cat={value}{FILTER_SUFFIX}"
        genres.append(Genre(name, url))
    return genres


def search_url(query: str) -> str:
    return f"{BASE_URL}/?do=search&subaction=search&story={quote(query, safe='')}"


def parse_titles(html_text: str) -> list[Title]:
    page = COMMENT.sub("", html_text)
    titles: list[Title] = []
    blocks = CARD_BLOCK.findall(page)
    for block in blocks:
        card = CARD.search(block)
        if not card:
            continue
        poster = _poster_url(block)
        if poster:
            poster = urljoin(BASE_URL, poster)
        titles.append(
            Title(
                _plain(card.group(2)),
                urljoin(BASE_URL, card.group(1)),
                poster,
                _first(CARD_YEAR, block),
                _first(CARD_RATING, block),
            )
        )
    if not titles:
        # Unfamiliar markup: still list the titles, just without the extras.
        for url, label in CARD.findall(page):
            titles.append(Title(_plain(label), urljoin(BASE_URL, url)))
    return titles


def _extract_balanced(text: str, start: int) -> str:
    open_char = text[start]
    close_char = "]" if open_char == "[" else "}"
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == open_char:
            depth += 1
        elif char == close_char:
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return text[start:]


def _first_source_url(languages: list) -> str | None:
    chosen = None
    for language in languages:
        if not isinstance(language, dict):
            continue
        sources = language.get("sources")
        if not sources:
            continue
        if chosen is None:
            chosen = language
        if GEORGIAN_LABEL in str(language.get("label", "")):
            chosen = language
            break
    if chosen is None:
        return None
    first = chosen["sources"][0]
    return first.get("file") if isinstance(first, dict) else None


def _request_languages(token: str) -> list | None:
    """Asks the same endpoint the site's player uses to turn a token into languages."""
    response = networking.post(
        _SESSION,
        EPISODE_API_URL,
        data={"token": token},
        headers={"X-JWP-Episode": "1", "Referer": BASE_URL + "/"},
    )
    if not response.ok:
        return None
    try:
        languages = response.json().get("languages")
    except ValueError:
        return None
    return languages if isinstance(languages, list) and languages else None


def _resolve_lazy_languages(page: str) -> dict[str, list]:
    """Resolve every token once, in parallel: a series can have dozens of episodes."""
    tokens = set(LAZY_TOKEN.findall(page))
    resolved: dict[str, list] = {}
    if not tokens:
        return resolved
    with ThreadPoolExecutor(max_workers=min(8, len(tokens))) as pool:
        futures = {pool.submit(_request_languages, token): token for token in tokens}
        for future in as_completed(futures):
            try:
                languages = future.result()
            except Exception:
                languages = None
            if languages:
                resolved[futures[future]] = languages
    return resolved


def _languages_for(entry: dict, lazy_languages: dict[str, list]) -> list:
    """Languages of one entry: a resolved token, a direct list, or the entry itself."""
    all_languages: list = []
    token = entry.get("_lazyMovie") or entry.get("_lazyEpisode")
    if isinstance(token, str):
        languages = lazy_languages.get(token)
        if languages:
            all_languages.extend(languages)
    if not all_languages:
        languages = entry.get("languages")
        if isinstance(languages, list):
            all_languages.extend(languages)
    if not all_languages and isinstance(entry.get("sources"), list):
        all_languages.append(entry)
    return all_languages


def _playlist(segment: str) -> dict | None:
    match = SERIES_JSON.search(segment)
    if not match:
        return None
    try:
        value = json.loads(_extract_balanced(segment, match.end() - 1))
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _fill_movie(item: Item, segment: str, lazy_languages: dict[str, list]) -> bool:
    match = MOVIE_JSON.search(segment)
    if match:
        try:
            entries = json.loads(_extract_balanced(segment, match.end() - 1))
            all_languages: list = []
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict):
                        all_languages.extend(_languages_for(entry, lazy_languages))
            url = _first_source_url(all_languages)
        except (ValueError, TypeError, IndexError):
            url = None
        if url:
            item.movie_url = url
            return True
    # Current film pages present the dubbing options as a one-season playlist.
    playlist = _playlist(segment)
    if not playlist:
        return False

    def sort_key(key: str):
        try:
            return (0, int(key), "")
        except ValueError:
            return (1, 0, key)

    for key in sorted(playlist.keys(), key=sort_key):
        for entry in playlist.get(key) or []:
            if not isinstance(entry, dict):
                continue
            url = _first_source_url(_languages_for(entry, lazy_languages))
            if url:
                item.movie_url = url
                return True
    return False


def _fill_series(item: Item, segment: str, lazy_languages: dict[str, list]) -> bool:
    playlist = _playlist(segment)
    if not playlist:
        return False

    def sort_key(key: str):
        try:
            return (0, int(key), "")
        except ValueError:
            return (1, 0, key)

    for key in sorted(playlist.keys(), key=sort_key):
        episodes: list[Episode] = []
        for index, entry in enumerate(playlist.get(key) or []):
            if not isinstance(entry, dict):
                continue
            url = _first_source_url(_languages_for(entry, lazy_languages))
            if url:
                episodes.append(Episode(str(entry.get("title", index + 1)), url))
        if episodes:
            item.seasons.append(Season(str(key), episodes))
    return bool(item.seasons)


def _language_rank(panel_id: str) -> int:
    """Georgian first, then Russian, then English (dubleaudio is a Georgian film panel)."""
    lowered = panel_id.lower()
    if "geo" in lowered or "duble" in lowered:
        return 0
    if "rus" in lowered:
        return 1
    if "eng" in lowered:
        return 2
    return 0


def parse_item(html_text: str) -> Item:
    page = COMMENT.sub("", html_text)
    lazy_languages = _resolve_lazy_languages(page)
    panels: list[tuple[int, int, str]] = []
    for match in PANEL.finditer(page):
        if panels:
            previous = panels[-1]
            panels[-1] = (previous[0], match.start(), previous[2])
        panels.append((match.end(), len(page), match.group(1)))

    ordered = sorted(panels, key=lambda panel: _language_rank(panel[2]))
    item = Item()
    for start, end, panel_id in ordered:
        segment = page[start:end]
        if "series" in panel_id.lower():
            if _fill_series(item, segment, lazy_languages):
                return item
        elif _fill_movie(item, segment, lazy_languages):
            return item
    return item
