from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import build_router
from app.core.config import settings
from app.providers.netease_music import NetEaseMusicProvider
from app.repositories.store import SQLiteStore
from app.services.dj_orchestrator import DJOrchestrator
from app.services.event_stream import SessionEventHub
from app.services.llm_service import LLMService
from app.services.music_style_service import MusicStyleService
from app.services.song_library import SongLibrary
from app.services.tts_service import TTSService


def create_app() -> FastAPI:
    app = FastAPI(title="Personal AI DJ Radio", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        allow_credentials=True,
    )

    @app.middleware("http")
    async def no_store_static_assets(request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    song_library = SongLibrary(settings.songs_path)
    store = SQLiteStore(settings.db_path)
    store.upsert_songs(song_library.songs)
    style_service = MusicStyleService(settings.music_style_path)
    llm = LLMService(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        model=settings.deepseek_model,
    )
    netease_provider = NetEaseMusicProvider(
        cache_path=settings.netease_cache_path,
        enabled=settings.netease_music_enabled,
        api_base=settings.netease_music_api_base,
        audio_enabled=settings.netease_music_audio_enabled,
        audio_api_base=settings.netease_music_audio_api_base,
        cookie=settings.netease_music_cookie,
        audio_level=settings.netease_music_audio_level,
        probe_audio=settings.netease_music_probe_audio,
    )
    event_hub = SessionEventHub()
    tts_service = TTSService(
        cache_dir=settings.tts_cache_dir,
        azure_speech_key=settings.azure_speech_key,
        azure_speech_region=settings.azure_speech_region,
        azure_tts_voice=settings.azure_tts_voice,
        azure_tts_style=settings.azure_tts_style,
        azure_tts_style_degree=settings.azure_tts_style_degree,
        azure_tts_role=settings.azure_tts_role,
        azure_tts_rate=settings.azure_tts_rate,
        azure_tts_pitch=settings.azure_tts_pitch,
        azure_tts_volume=settings.azure_tts_volume,
        azure_tts_sentence_silence_ms=settings.azure_tts_sentence_silence_ms,
        azure_tts_output_format=settings.azure_tts_output_format,
        azure_tts_preprocess=settings.azure_tts_preprocess,
    )
    orchestrator = DJOrchestrator(
        store=store,
        song_library=song_library,
        llm_service=llm,
        netease_provider=netease_provider,
        tts_service=tts_service,
        music_style_service=style_service,
        event_hub=event_hub,
        recent_dedupe_session_limit=settings.recent_dedupe_session_limit,
        recent_dedupe_song_limit=settings.recent_dedupe_song_limit,
    )
    app.include_router(build_router(orchestrator, style_service, event_hub))

    static_dir = Path(__file__).resolve().parents[1] / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
    app.mount("/cache", StaticFiles(directory=settings.cache_dir), name="cache")

    @app.get("/")
    async def index():
        return FileResponse(
            static_dir / "index.html",
            headers={"Cache-Control": "no-store"},
        )

    return app


app = create_app()
