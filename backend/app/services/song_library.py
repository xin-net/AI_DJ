from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class SongLibrary:
    def __init__(self, songs_path: Path) -> None:
        self.songs_path = songs_path
        self._songs: list[dict[str, Any]] = []
        self.reload()

    def reload(self) -> None:
        payload = json.loads(self.songs_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or "songs" not in payload:
            raise ValueError("songs.json must be an object with a songs field")
        songs = payload["songs"]
        if not isinstance(songs, list):
            raise ValueError("songs must be a list")
        validated: list[dict[str, Any]] = []
        for idx, song in enumerate(songs, start=1):
            if not isinstance(song, dict):
                raise ValueError(f"song #{idx} must be an object")
            for key in ("id", "title", "artist", "album"):
                if key not in song:
                    raise ValueError(f"song #{idx} missing key: {key}")
            validated.append(
                {
                    "id": str(song["id"]),
                    "title": str(song["title"]).strip(),
                    "artist": str(song["artist"]).strip(),
                    "album": str(song["album"]).strip(),
                }
            )
        self._songs = validated

    @property
    def songs(self) -> list[dict[str, Any]]:
        return self._songs

    def find_album(self, title: str, artist: str) -> str:
        key_t = title.strip().lower()
        key_a = artist.strip().lower()
        for song in self._songs:
            if song["title"].lower() == key_t and song["artist"].lower() == key_a:
                return song.get("album", "")
        return ""

    def find_song(self, title: str, artist: str) -> dict[str, Any] | None:
        key_t = title.strip().lower()
        key_a = artist.strip().lower()
        for song in self._songs:
            if song["title"].lower() == key_t and song["artist"].lower() == key_a:
                return dict(song)
        return None
