from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config import settings
from app.providers.netease_music import NetEaseMusicProvider
from app.repositories.store import SQLiteStore
from app.services.dj_orchestrator import DJOrchestrator
from app.services.event_stream import SessionEventHub
from app.services.llm_service import LLMService
from app.services.music_style_service import MusicStyleService
from app.services.song_library import SongLibrary
from app.services.tts_service import TTSService


class TraceLLMService(LLMService):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls: list[dict] = []

    async def _chat(self, system_prompt: str, user_prompt: str, temperature: float) -> str:
        out = await super()._chat(system_prompt, user_prompt, temperature)
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
                "raw_output": out,
            }
        )
        return out


def decode_escaped(value: str) -> str:
    if "\\u" in value or "\\n" in value:
        return bytes(value, "utf-8").decode("unicode_escape")
    return value


async def run_trace(user_input: str) -> Path:
    song_library = SongLibrary(settings.songs_path)
    store = SQLiteStore(settings.db_path)
    store.upsert_songs(song_library.songs)
    style_service = MusicStyleService(settings.music_style_path)

    llm = TraceLLMService(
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
    ack = await orchestrator.start_message(user_input, tts_preset="radio_host")
    q = await event_hub.subscribe(ack.session_id)
    final_event = None
    while True:
        evt = await asyncio.wait_for(q.get(), timeout=300.0)
        if evt["event"] in {"plan_ready", "plan_failed"}:
            final_event = evt
            break
    await event_hub.unsubscribe(ack.session_id, q)

    if final_event is None:
        raise RuntimeError("plan generation did not finish")

    result = final_event["data"]
    payload = {
        "trace_time": datetime.now().isoformat(),
        "user_input": user_input,
        "model": settings.deepseek_model,
        "calls_count": len(llm.calls),
        "llm_calls": llm.calls,
        "ack": ack.model_dump(),
        "final_event": final_event["event"],
        "final_response": result if final_event["event"] == "plan_ready" else None,
        "failure": result if final_event["event"] == "plan_failed" else None,
    }
    out_dir = settings.project_root / "data" / "debug"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"pipeline_trace_full_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_file


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, help="User input text")
    parser.add_argument(
        "--escaped",
        action="store_true",
        help="Decode --input as unicode_escape (for ASCII-safe shell passing)",
    )
    args = parser.parse_args()
    user_input = decode_escaped(args.input) if args.escaped else args.input
    out_file = asyncio.run(run_trace(user_input))
    print(str(out_file))


if __name__ == "__main__":
    main()
