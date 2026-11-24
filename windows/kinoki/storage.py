"""Local state: favorites, recently watched titles, positions and watched flags.

Mirrors the SharedPreferences files used by the Android app, stored as one JSON
file under %APPDATA%\\KinoKi.  Stream URLs carry a changing signature, so only
the part before '?' is used as a key, exactly like Progress.java.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from .site import Title

MIN_RESUME_MS = 10_000
FINISHED_MARGIN_MS = 60_000
WATCHED_FRACTION = 0.9
RECENT_LIMIT = 10


def _state_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "KinoKi" / "state.json"


def _key(url: str) -> str:
    query = url.find("?")
    return url if query < 0 else url[:query]


class State:
    def __init__(self, path: Path | None = None):
        self.path = path or _state_path()
        self.lock = threading.RLock()
        self.data: dict = {"favorites": [], "recent": [], "progress": {}, "watched": {}}
        self._load()

    def _load(self) -> None:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                for key in ("favorites", "recent", "progress", "watched"):
                    if key in loaded:
                        self.data[key] = loaded[key]
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(self.data, handle, ensure_ascii=False)
            os.replace(temporary, self.path)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass

    # ---- title lists -------------------------------------------------------------------------------------------

    def _all(self, name: str) -> list[Title]:
        return [Title.from_json(value) for value in self.data.get(name, []) if isinstance(value, dict)]

    def favorites_all(self) -> list[Title]:
        with self.lock:
            return self._all("favorites")

    def recent_all(self) -> list[Title]:
        with self.lock:
            return self._all("recent")

    def favorites_contains(self, url: str) -> bool:
        with self.lock:
            return any(item.get("u") == url for item in self.data.get("favorites", []))

    def _add_first(self, name: str, title: Title, limit: int) -> None:
        items = [item for item in self.data.get(name, []) if item.get("u") != title.url]
        items.insert(0, title.to_json())
        self.data[name] = items[:limit]
        self._save()

    def favorites_add_first(self, title: Title) -> None:
        with self.lock:
            self._add_first("favorites", title, len(self.data.get("favorites", [])) + 1)

    def favorites_toggle(self, title: Title) -> bool:
        with self.lock:
            if self.favorites_contains(title.url):
                self.data["favorites"] = [
                    item for item in self.data.get("favorites", []) if item.get("u") != title.url
                ]
                self._save()
                return False
            self._add_first("favorites", title, 1_000_000)
            return True

    def recent_add_first(self, title: Title) -> None:
        with self.lock:
            self._add_first("recent", title, RECENT_LIMIT)

    # ---- playback progress --------------------------------------------------------------------------------------

    def progress_get(self, url: str) -> int:
        with self.lock:
            position = int(self.data.get("progress", {}).get(_key(url), 0))
        return position if position >= MIN_RESUME_MS else 0

    def progress_save(self, url: str, position_ms: int, duration_ms: int) -> None:
        with self.lock:
            key = _key(url)
            progress = self.data.setdefault("progress", {})
            if position_ms < MIN_RESUME_MS or (
                duration_ms > 0 and position_ms > duration_ms - FINISHED_MARGIN_MS
            ):
                progress.pop(key, None)
            else:
                progress[key] = int(position_ms)
            self._save()

    def is_watched(self, watch_key: str) -> bool:
        with self.lock:
            return bool(self.data.get("watched", {}).get(_key(watch_key), False))

    def mark_watched_if_done(self, watch_key: str, position_ms: int, duration_ms: int) -> None:
        if duration_ms <= 0 or position_ms < duration_ms * WATCHED_FRACTION:
            return
        with self.lock:
            self.data.setdefault("watched", {})[_key(watch_key)] = True
            self._save()
