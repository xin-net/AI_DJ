from __future__ import annotations

import json
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
import re

import httpx


class NetEaseMusicProvider:
    def __init__(
        self,
        cache_path: Path,
        enabled: bool = True,
        api_base: str = "https://music.163.com",
        audio_enabled: bool = False,
        audio_api_base: str = "",
        cookie: str = "",
        audio_level: str = "exhigh",
        probe_audio: bool = True,
    ) -> None:
        self.cache_path = cache_path
        self.enabled = enabled
        self.api_base = api_base.rstrip("/")
        self.audio_enabled = audio_enabled
        self.audio_api_base = audio_api_base.rstrip("/")
        self.cookie = cookie.strip()
        self.audio_level = audio_level
        self.probe_audio = probe_audio
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.cache_path.exists():
            self.cache_path.write_text("{}", encoding="utf-8")

    def _cache_key(self, title: str, artist: str) -> str:
        return f"{title.strip().lower()}::{artist.strip().lower()}"

    def _read_cache(self) -> dict[str, Any]:
        try:
            raw = self.cache_path.read_text(encoding="utf-8-sig").strip()
            return json.loads(raw) if raw else {}
        except Exception:
            return {}

    def _write_cache(self, data: dict[str, Any]) -> None:
        self.cache_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def discovered_songs(self, limit: int = 80) -> list[dict[str, Any]]:
        cache = self._read_cache()
        songs: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for item in cache.values():
            if not isinstance(item, dict):
                continue
            normalized = self._normalize_cached_result(item)
            if not normalized.get("playable"):
                continue
            title = str(normalized.get("title", "")).strip()
            artist = str(normalized.get("artist", "")).strip()
            if not title or not artist:
                continue
            key = (title.lower(), artist.lower())
            if key in seen:
                continue
            seen.add(key)
            songs.append(
                {
                    "title": title,
                    "artist": artist,
                    "album": str(normalized.get("album", "")).strip(),
                    "song_id": str(normalized.get("song_id", "")).strip(),
                    "playback_mode": normalized.get("playback_mode", ""),
                    "verification": normalized.get("verification", ""),
                    "source": "discovered_netease",
                }
            )
        songs.sort(key=lambda item: (item.get("artist", ""), item.get("title", "")))
        return songs[: max(0, limit)]

    def build_search_url(self, title: str, artist: str) -> str:
        q = urllib.parse.quote_plus(f"{title} {artist}")
        return f"https://music.163.com/#/search/m/?s={q}&type=1"

    def build_song_url(self, song_id: str | int) -> str:
        return f"https://music.163.com/#/song?id={song_id}" if song_id else ""

    def build_outchain_url(self, song_id: str | int) -> str:
        if not song_id:
            return ""
        return f"https://music.163.com/outchain/player?type=2&id={song_id}&auto=1&height=66"

    async def get_playback_entry(self, song: dict[str, Any]) -> dict[str, Any]:
        title = song.get("title", "")
        artist = song.get("artist", "")
        artist_aliases = song.get("artist_aliases") or []
        key = self._cache_key(title, artist)
        cache = self._read_cache()
        if key in cache:
            cached = self._normalize_cached_result(cache[key])
            resolved = cached
            if self._should_retry_cached_failure(cached):
                resolved = await self.search_song(title, artist, artist_aliases=artist_aliases)
            elif self._should_refresh_audio(cached):
                audio = await self._resolve_audio_url(cached.get("song_id"))
                resolved = self._apply_audio_refresh(cached, audio)
            cacheable = self._cacheable_result(resolved)
            if cacheable != cache[key]:
                latest = self._read_cache()
                latest[key] = {**cacheable, "updated_at": datetime.now(UTC).isoformat()}
                self._write_cache(latest)
            return self._entry_from_resolved(song, resolved)

        result = await self.search_song(title, artist, artist_aliases=artist_aliases)
        latest = self._read_cache()
        latest[key] = {
            **self._cacheable_result(result),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        self._write_cache(latest)
        return self._entry_from_resolved(song, result)

    async def search_song(self, title: str, artist: str, artist_aliases: list[str] | None = None) -> dict[str, Any]:
        if not self.enabled:
            return self._unavailable_entry(title, artist, "netease_disabled")

        url = f"{self.api_base}/api/search/get/web"
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://music.163.com/",
            "Accept": "application/json,text/plain,*/*",
        }
        candidates: list[dict[str, Any]] = []
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                for query in self._search_queries(title, artist, artist_aliases=artist_aliases or []):
                    params = {"s": query, "type": 1, "limit": 8, "offset": 0}
                    resp = await client.get(url, params=params, headers=headers)
                    if resp.status_code >= 400:
                        continue
                    payload = resp.json()
                    candidates = self._extract_song_list(payload)
                    selected = self._pick_song(candidates, title, artist, artist_aliases=artist_aliases or [])
                    if selected:
                        break
                else:
                    selected = None
        except Exception:
            return self._unavailable_entry(title, artist, "netease_search_failed")
        if not selected:
            return self._unavailable_entry(title, artist, "netease_search_no_match")

        song_id = selected.get("song_id") or selected.get("id")
        outchain_url = self.build_outchain_url(song_id)
        audio = await self._resolve_audio_url(song_id)
        audio_url = audio.get("audio_url", "")
        playback_mode = "audio_url" if audio_url else "netease_outchain" if outchain_url else "search_entry"
        return {
            "ok": bool(audio_url or outchain_url),
            "source": "netease_api",
            "title": selected.get("title") or title,
            "artist": selected.get("artist") or artist,
            "album": selected.get("album", ""),
            "song_id": str(song_id or ""),
            "page_url": self.build_song_url(song_id),
            "play_url": audio_url or outchain_url or self.build_search_url(title, artist),
            "audio_url": audio_url,
            "outchain_url": outchain_url,
            "playback_mode": playback_mode,
            "playable": bool(audio_url or outchain_url),
            "verification": audio.get("verification")
            or audio.get("audio_verification")
            or ("netease_outchain_ready" if outchain_url else "netease_no_song_id"),
            "api_song": selected,
            **audio,
        }

    def _should_refresh_audio(self, cached: dict[str, Any]) -> bool:
        return bool(
            self.audio_enabled
            and self.audio_api_base
            and cached.get("song_id")
        )

    def _should_retry_cached_failure(self, cached: dict[str, Any]) -> bool:
        if cached.get("playable") and cached.get("audio_url"):
            return False
        verification = str(cached.get("verification") or cached.get("audio_verification") or "")
        return verification in {
            "netease_search_no_match",
            "netease_search_failed",
            "netease_audio_no_url",
            "netease_audio_empty_response",
            "netease_audio_request_failed",
            "netease_audio_probe_failed",
        } or not cached.get("song_id")

    def _apply_audio_refresh(self, cached: dict[str, Any], audio: dict[str, Any]) -> dict[str, Any]:
        refreshed = dict(cached)
        if audio.get("audio_url"):
            refreshed.update(audio)
            refreshed["play_url"] = audio["audio_url"]
            refreshed["playback_mode"] = "audio_url"
            refreshed["playable"] = True
            refreshed["verification"] = "netease_audio_url_ready"
            return refreshed

        refreshed.pop("audio_url", None)
        refreshed.update({k: v for k, v in audio.items() if k != "audio_url"})
        outchain_url = refreshed.get("outchain_url")
        if outchain_url:
            refreshed["play_url"] = outchain_url
            refreshed["playback_mode"] = "netease_outchain"
            refreshed["playable"] = True
            refreshed["verification"] = audio.get("audio_verification") or "netease_outchain_ready"
        else:
            refreshed["playback_mode"] = "search_entry"
            refreshed["playable"] = False
            refreshed["verification"] = audio.get("audio_verification") or refreshed.get("verification", "")
        return refreshed

    def _cacheable_result(self, result: dict[str, Any]) -> dict[str, Any]:
        cacheable = dict(result)
        cacheable.pop("api_song", None)
        if cacheable.get("audio_url"):
            cacheable["play_url"] = cacheable["audio_url"]
            cacheable["playback_mode"] = "audio_url"
            cacheable["playable"] = True
            cacheable["verification"] = "netease_audio_url_ready"
        elif cacheable.get("outchain_url"):
            cacheable["play_url"] = cacheable["outchain_url"]
            cacheable["playback_mode"] = "netease_outchain"
            cacheable["playable"] = True
            cacheable["verification"] = cacheable.get("audio_verification") or "netease_outchain_ready"
        return cacheable

    async def _resolve_audio_url(self, song_id: str | int | None) -> dict[str, Any]:
        if not (self.audio_enabled and self.audio_api_base and song_id):
            return {}
        url = f"{self.audio_api_base}/song/url/v1"
        params: dict[str, Any] = {"id": song_id, "level": self.audio_level}
        headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"}
        if self.cookie:
            params["cookie"] = self.cookie
            headers["Cookie"] = self.cookie
        try:
            async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
                resp = await client.get(url, params=params, headers=headers)
            if resp.status_code >= 400:
                return {"audio_verification": f"netease_audio_http_{resp.status_code}"}
            payload = resp.json()
        except Exception:
            return {"audio_verification": "netease_audio_request_failed"}

        data = payload.get("data", [])
        if not isinstance(data, list) or not data:
            return {"audio_verification": "netease_audio_empty_response"}
        item = data[0] if isinstance(data[0], dict) else {}
        audio_url = item.get("url") or ""
        if item.get("freeTrialInfo"):
            return {
                "audio_verification": "netease_audio_free_trial_only",
                "netease_audio_code": item.get("code"),
                "netease_audio_free_trial_info": item.get("freeTrialInfo"),
                "netease_audio_time": item.get("time"),
            }
        if not audio_url:
            return {
                "audio_verification": "netease_audio_no_url",
                "netease_audio_code": item.get("code"),
                "netease_audio_free_trial_info": item.get("freeTrialInfo"),
            }
        if self.probe_audio and not await self._probe_audio_url(audio_url):
            return {
                "audio_verification": "netease_audio_probe_failed",
                "audio_url": "",
                "netease_audio_code": item.get("code"),
            }
        return {
            "audio_url": audio_url,
            "playback_mode": "audio_url",
            "play_url": audio_url,
            "playable": True,
            "verification": "netease_audio_url_ready",
            "audio_verification": "netease_audio_url_ready",
            "netease_audio_level": self.audio_level,
            "netease_audio_bitrate": item.get("br"),
            "netease_audio_type": item.get("type"),
            "netease_audio_time": item.get("time"),
            "netease_audio_expires_in": item.get("expi"),
            "netease_audio_code": item.get("code"),
        }

    async def _probe_audio_url(self, url: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                resp = await client.get(url, headers={"Range": "bytes=0-0", "User-Agent": "Mozilla/5.0"})
        except Exception:
            return False
        if resp.status_code not in {200, 206}:
            return False
        content_type = resp.headers.get("content-type", "").lower()
        return (
            "audio" in content_type
            or "mpeg" in content_type
            or url.lower().split("?", 1)[0].endswith((".mp3", ".m4a", ".flac", ".aac"))
        )

    def _extract_song_list(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        raw_songs = payload.get("result", {}).get("songs", [])
        if not isinstance(raw_songs, list):
            return []
        output: list[dict[str, Any]] = []
        for item in raw_songs:
            artists = item.get("artists") or item.get("ar") or []
            artist_names = " / ".join(
                str(part.get("name", ""))
                for part in artists
                if isinstance(part, dict) and part.get("name")
            )
            album = item.get("album") or item.get("al") or {}
            output.append(
                {
                    "id": item.get("id", ""),
                    "song_id": item.get("id", ""),
                    "title": item.get("name", ""),
                    "artist": artist_names,
                    "album": album.get("name", "") if isinstance(album, dict) else "",
                    "fee": item.get("fee"),
                    "status": item.get("status"),
                }
            )
        return [item for item in output if item.get("title")]

    def _search_queries(self, title: str, artist: str, artist_aliases: list[str] | None = None) -> list[str]:
        variants = [title]
        simplified = self._strip_parenthetical(title)
        if simplified and simplified not in variants:
            variants.append(simplified)
        if " (" in title:
            head = title.split(" (", 1)[0].strip()
            if head and head not in variants:
                variants.append(head)
        queries = []
        artist_variants = self._artist_variants(artist, artist_aliases or [])
        for item in variants:
            for artist_variant in artist_variants:
                query = f"{item} {artist_variant}".strip()
                if query and query not in queries:
                    queries.append(query)
            if item and item not in queries:
                queries.append(item)
        return queries

    def _pick_song(
        self,
        candidates: list[dict[str, Any]],
        title: str,
        artist: str,
        artist_aliases: list[str] | None = None,
    ) -> dict[str, Any] | None:
        if not candidates:
            return None
        normalized_title = self._normalize(title)
        normalized_title_simple = self._normalize(self._strip_parenthetical(title))
        normalized_artists = {self._normalize(item) for item in self._artist_variants(artist, artist_aliases or []) if item}
        for item in candidates:
            item_title = self._normalize(item.get("title", ""))
            item_artist = self._normalize(item.get("artist", ""))
            title_matches = item_title == normalized_title or (
                normalized_title_simple and item_title == normalized_title_simple
            )
            artist_matches = any(
                normalized_artist in item_artist or item_artist in normalized_artist
                for normalized_artist in normalized_artists
            )
            if title_matches and artist_matches:
                return item
        return None

    def _artist_variants(self, artist: str, artist_aliases: list[str] | None = None) -> list[str]:
        variants: list[str] = []
        raw = str(artist).strip()
        for item in [raw, *(artist_aliases or [])]:
            item = str(item).strip()
            if item and item not in variants:
                variants.append(item)
        return variants

    def _strip_parenthetical(self, value: str) -> str:
        text = str(value)
        text = re.sub(r"\s*\([^)]*\)\s*", " ", text)
        text = re.sub(r"\s*（[^）]*）\s*", " ", text)
        return " ".join(text.split())

    def _normalize_cached_result(self, cached: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(cached)
        song_id = normalized.get("song_id") or normalized.get("songid") or normalized.get("id")
        if song_id:
            normalized["song_id"] = str(song_id)
            normalized.setdefault("page_url", self.build_song_url(song_id))
            normalized.setdefault("outchain_url", self.build_outchain_url(song_id))
        if normalized.get("audio_url"):
            normalized["play_url"] = normalized["audio_url"]
            normalized["playback_mode"] = "audio_url"
            normalized["playable"] = True
            normalized["verification"] = "netease_audio_url_ready"
        elif normalized.get("outchain_url"):
            normalized.setdefault("play_url", normalized["outchain_url"])
            normalized["playback_mode"] = "netease_outchain"
            normalized["playable"] = True
            normalized.setdefault("verification", "netease_outchain_ready")
        else:
            normalized.setdefault("playback_mode", "search_entry")
            normalized.setdefault("playable", False)
        return normalized

    def _entry_from_resolved(self, song: dict[str, Any], resolved: dict[str, Any]) -> dict[str, Any]:
        return {
            "title": resolved.get("title") or song.get("title", ""),
            "artist": resolved.get("artist") or song.get("artist", ""),
            "album": resolved.get("album") or song.get("album", ""),
            "play_url": resolved.get("play_url") or self.build_search_url(song.get("title", ""), song.get("artist", "")),
            "page_url": resolved.get("page_url") or self.build_search_url(song.get("title", ""), song.get("artist", "")),
            "audio_url": resolved.get("audio_url", ""),
            "outchain_url": resolved.get("outchain_url", ""),
            "playback_mode": resolved.get("playback_mode", "search_entry"),
            "source": resolved.get("source", "netease_api"),
            "playable": resolved.get("playable", False),
            "verification": resolved.get("verification", ""),
            "song_id": str(resolved.get("song_id", "")),
        }

    def _unavailable_entry(self, title: str, artist: str, reason: str) -> dict[str, Any]:
        search_url = self.build_search_url(title, artist)
        return {
            "ok": False,
            "source": "netease_api",
            "title": title,
            "artist": artist,
            "album": "",
            "play_url": search_url,
            "page_url": search_url,
            "audio_url": "",
            "outchain_url": "",
            "playback_mode": "search_entry",
            "playable": False,
            "verification": reason,
        }

    def _normalize(self, value: str) -> str:
        return "".join(str(value).lower().split())
