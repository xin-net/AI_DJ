from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    project_root: Path
    data_dir: Path
    cache_dir: Path
    db_path: Path
    songs_path: Path
    music_style_path: Path
    netease_cache_path: Path
    tts_cache_dir: Path
    netease_music_enabled: bool
    netease_music_api_base: str
    netease_music_audio_enabled: bool
    netease_music_audio_api_base: str
    netease_music_cookie: str
    netease_music_audio_level: str
    netease_music_probe_audio: bool
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    azure_speech_key: str
    azure_speech_region: str
    azure_tts_voice: str
    azure_tts_style: str
    azure_tts_style_degree: float
    azure_tts_role: str
    azure_tts_rate: str
    azure_tts_pitch: str
    azure_tts_volume: str
    azure_tts_sentence_silence_ms: int
    azure_tts_output_format: str
    azure_tts_preprocess: bool
    recent_dedupe_session_limit: int
    recent_dedupe_song_limit: int
    host: str
    port: int


def _as_float(value: str, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _as_int(value: str, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _as_bool(value: str, default: bool) -> bool:
    if value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def load_settings() -> Settings:
    project_root = Path(__file__).resolve().parents[3]
    load_dotenv(project_root / "backend" / ".env", override=True, encoding="utf-8-sig")
    load_dotenv(project_root / "backend" / ".env.local", override=True, encoding="utf-8-sig")
    data_dir = project_root / "data"
    cache_dir = data_dir / "cache"
    return Settings(
        project_root=project_root,
        data_dir=data_dir,
        cache_dir=cache_dir,
        db_path=project_root / "backend" / "app.db",
        songs_path=data_dir / "songs.json",
        music_style_path=data_dir / "music_style.md",
        netease_cache_path=cache_dir / "netease_music_links.json",
        tts_cache_dir=cache_dir / "tts",
        netease_music_enabled=_as_bool(os.getenv("NETEASE_MUSIC_ENABLED", "true"), True),
        netease_music_api_base=os.getenv("NETEASE_MUSIC_API_BASE", "https://music.163.com"),
        netease_music_audio_enabled=_as_bool(os.getenv("NETEASE_MUSIC_AUDIO_ENABLED", "false"), False),
        netease_music_audio_api_base=os.getenv("NETEASE_MUSIC_AUDIO_API_BASE", ""),
        netease_music_cookie=os.getenv("NETEASE_MUSIC_COOKIE", ""),
        netease_music_audio_level=os.getenv("NETEASE_MUSIC_AUDIO_LEVEL", "exhigh"),
        netease_music_probe_audio=_as_bool(os.getenv("NETEASE_MUSIC_PROBE_AUDIO", "true"), True),
        deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", ""),
        deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
        deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-v4-pro"),
        azure_speech_key=os.getenv("AZURE_SPEECH_KEY", ""),
        azure_speech_region=os.getenv("AZURE_SPEECH_REGION", ""),
        azure_tts_voice=os.getenv("AZURE_TTS_VOICE", "zh-CN-YunxiNeural"),
        azure_tts_style=os.getenv("AZURE_TTS_STYLE", "chat"),
        azure_tts_style_degree=_as_float(os.getenv("AZURE_TTS_STYLE_DEGREE", "0.55"), 0.55),
        azure_tts_role=os.getenv("AZURE_TTS_ROLE", ""),
        azure_tts_rate=os.getenv("AZURE_TTS_RATE", "-15%"),
        azure_tts_pitch=os.getenv("AZURE_TTS_PITCH", "-1%"),
        azure_tts_volume=os.getenv("AZURE_TTS_VOLUME", "+0%"),
        azure_tts_sentence_silence_ms=_as_int(os.getenv("AZURE_TTS_SENTENCE_SILENCE_MS", "360"), 360),
        azure_tts_output_format=os.getenv(
            "AZURE_TTS_OUTPUT_FORMAT",
            "audio-24khz-96kbitrate-mono-mp3",
        ),
        azure_tts_preprocess=_as_bool(os.getenv("AZURE_TTS_PREPROCESS", "true"), True),
        recent_dedupe_session_limit=_as_int(os.getenv("RECENT_DEDUPE_SESSION_LIMIT", "12"), 12),
        recent_dedupe_song_limit=_as_int(os.getenv("RECENT_DEDUPE_SONG_LIMIT", "16"), 16),
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
    )


settings = load_settings()
