from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.schemas.dj import (
    DJAckResponse,
    DJMessageRequest,
    FinishSessionRequest,
    InterruptSessionRequest,
    MusicStyleUpdateRequest,
    PlaybackEventRequest,
    SessionDetail,
    SessionSummary,
    TTSPreviewRequest,
)
from app.services.dj_orchestrator import DJOrchestrator
from app.services.event_stream import SessionEventHub
from app.services.llm_service import LLMGenerationError
from app.services.music_style_service import MusicStyleService


def _sse_pack(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _build_plan_ready_from_session(session: dict[str, Any], run_id: str | None = None) -> dict[str, Any] | None:
    plan = session.get("plan") or {}
    live_queue = plan.get("live_queue")
    if not isinstance(live_queue, list) or not live_queue:
        return None
    plan_run_id = plan.get("run_id")
    if run_id and plan_run_id != run_id:
        return None
    instant_reply = ""
    for msg in reversed(session.get("messages", [])):
        if msg.get("role") == "assistant_ack":
            instant_reply = msg.get("content", "")
            break
    return {
        "session_id": session["session_id"],
        "run_id": plan_run_id or "",
        "instant_reply": instant_reply,
        "mood_reading": plan.get("mood_reading", ""),
        "surface_emotion": plan.get("surface_emotion", ""),
        "deep_need": plan.get("deep_need", ""),
        "mood_arc": plan.get("mood_arc", ""),
        "closing_script": plan.get("closing_script", ""),
        "memory_note": plan.get("memory_note", ""),
        "live_queue": live_queue,
        "playback_buffer": plan.get("playback_buffer", []),
        "state": "LIVE",
    }


def _replayable_run_events(session: dict[str, Any], run_id: str | None = None) -> list[tuple[str, dict[str, Any]]]:
    replayable_types = {
        "plan_started",
        "plan_skeleton_ready",
        "validation_started",
        "slot_validated",
        "reselect_started",
        "reselect_ready",
        "slot_ready",
        "closing_ready",
        "buffer_ready",
        "plan_failed",
        "run_interrupted",
    }
    events: list[tuple[str, dict[str, Any]]] = []
    for event in session.get("events", []):
        event_type = event.get("event_type")
        payload = event.get("payload") or {}
        if event_type not in replayable_types:
            continue
        if run_id and payload.get("run_id") != run_id:
            continue
        payload.setdefault("session_id", session["session_id"])
        events.append((event_type, payload))
    return events


def _extract_style_keywords(content: str) -> list[str]:
    lines = content.splitlines()
    for index, line in enumerate(lines):
        if "核心风格关键词" not in line:
            continue
        candidates = []
        inline = line.split("核心风格关键词", 1)[-1].strip(" ：:-")
        if inline:
            candidates.append(inline)
        for next_line in lines[index + 1 :]:
            stripped = next_line.strip()
            if not stripped:
                continue
            if stripped.startswith("##"):
                break
            candidates.append(stripped.lstrip("-").strip())
            break
        joined = " / ".join(candidates)
        return [item.strip() for item in re.split(r"[/、,，|]", joined) if item.strip()]
    return []


def _session_user_message(session: dict[str, Any]) -> str:
    for msg in reversed(session.get("messages", [])):
        if msg.get("role") == "user":
            return msg.get("content", "")
    return ""


def _session_songs(session: dict[str, Any]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    songs = []

    def add_song(title: str, artist: str) -> None:
        title = (title or "").strip()
        artist = (artist or "").strip()
        key = (title.lower(), artist.lower())
        if not title or key in seen:
            return
        seen.add(key)
        songs.append({"title": title, "artist": artist})

    plan = session.get("plan") or {}
    queue = plan.get("live_queue") or []
    for item in queue:
        if item.get("type") == "song":
            add_song(item.get("title", ""), item.get("artist", ""))
    for event in session.get("events", []):
        payload = event.get("payload") or {}
        entries = payload.get("queue_entries") or []
        for item in entries:
            if item.get("type") == "song":
                add_song(item.get("title", ""), item.get("artist", ""))
    for event in session.get("playback_events", []):
        payload = event.get("payload") or {}
        if event.get("event_type") in {"song_started", "song_ended"}:
            add_song(payload.get("title", ""), payload.get("artist", ""))
    return songs


def _music_style_session_summary(session: dict[str, Any]) -> dict[str, Any]:
    plan = session.get("plan") or {}
    playback_events = session.get("playback_events") or []
    return {
        "session_id": session.get("session_id", ""),
        "confirmed_at": datetime.now().date().isoformat(),
        "user_message": _session_user_message(session),
        "surface_emotion": plan.get("surface_emotion", ""),
        "deep_need": plan.get("deep_need", ""),
        "mood_arc": plan.get("mood_arc", ""),
        "selected_songs": _session_songs(session),
        "playback_events": playback_events[-30:],
        "memory_note": plan.get("memory_note", ""),
    }


def _looks_corrupted_text(value: str) -> bool:
    if not value:
        return False
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", value))
    return not has_cjk and value.count("?") >= 3


def build_router(
    orchestrator: DJOrchestrator,
    music_style_service: MusicStyleService,
    event_hub: SessionEventHub,
) -> APIRouter:
    router = APIRouter(prefix="/api")

    def get_orchestrator() -> DJOrchestrator:
        return orchestrator

    @router.post("/dj/message", response_model=DJAckResponse)
    async def post_dj_message(
        payload: DJMessageRequest,
        svc: DJOrchestrator = Depends(get_orchestrator),
    ):
        try:
            return await svc.start_message(payload.message, payload.session_id, payload.tts_preset)
        except LLMGenerationError as exc:
            raise HTTPException(status_code=502, detail=exc.event_payload()) from exc

    @router.get("/tts/presets")
    async def get_tts_presets(svc: DJOrchestrator = Depends(get_orchestrator)):
        return {"presets": svc.tts_service.preset_list()}

    @router.post("/tts/preview")
    async def preview_tts(payload: TTSPreviewRequest, svc: DJOrchestrator = Depends(get_orchestrator)):
        presets = svc.tts_service.preset_list()
        requested = set(payload.presets or [item["id"] for item in presets])
        selected = [item for item in presets if item["id"] in requested]
        samples = await asyncio.gather(
            *[svc.tts_service.synthesize(payload.text, preset=item["id"]) for item in selected]
        )
        return {
            "text": payload.text,
            "samples": [
                {
                    "id": preset["id"],
                    "label": preset.get("label", preset["id"]),
                    "voice": preset.get("voice", ""),
                    "style": preset.get("style", ""),
                    "rate": preset.get("rate", ""),
                    "pitch": preset.get("pitch", ""),
                    **sample,
                }
                for preset, sample in zip(selected, samples, strict=False)
            ],
        }

    @router.get("/dj/session/{session_id}/stream")
    async def stream_session(
        session_id: str,
        request: Request,
        run_id: str | None = None,
        svc: DJOrchestrator = Depends(get_orchestrator),
    ):
        session = svc.get_session_detail(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="session not found")

        async def event_generator():
            q = await event_hub.subscribe(session_id)
            try:
                latest_session = svc.get_session_detail(session_id) or session
                replay = _build_plan_ready_from_session(latest_session, run_id=run_id)
                if replay:
                    yield _sse_pack("plan_ready", replay)
                    return

                for event_name, payload in _replayable_run_events(latest_session, run_id=run_id):
                    yield _sse_pack(event_name, payload)
                    if event_name == "plan_failed":
                        return

                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(q.get(), timeout=20.0)
                        yield _sse_pack(event["event"], event["data"])
                        if event["event"] in {"plan_ready", "plan_failed"}:
                            break
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                await event_hub.unsubscribe(session_id, q)

        headers = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
        return StreamingResponse(event_generator(), media_type="text/event-stream", headers=headers)

    @router.get("/dj/session/{session_id}", response_model=SessionDetail)
    async def get_session(session_id: str, svc: DJOrchestrator = Depends(get_orchestrator)):
        detail = svc.get_session_detail(session_id)
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        return SessionDetail.model_validate(detail)

    @router.get("/dj/session/{session_id}/playback-events")
    async def get_playback_events(session_id: str, svc: DJOrchestrator = Depends(get_orchestrator)):
        detail = svc.get_session_detail(session_id)
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        return {"session_id": session_id, "events": detail.get("playback_events", [])}

    @router.post("/dj/session/{session_id}/finish")
    async def finish_session(
        session_id: str,
        payload: FinishSessionRequest,
        svc: DJOrchestrator = Depends(get_orchestrator),
    ):
        session = svc.get_session_detail(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="session not found")
        was_finished = bool(session.get("finished_at"))
        svc.store.finish_session(session_id)
        if not was_finished and session.get("plan"):
            summary = _music_style_session_summary(session)
            music_style_service.record_session_summary(summary)
            svc.store.save_style_version(
                session_id,
                music_style_service.read(),
                "auto-lightweight-session-end",
            )
        if payload.remember_preference:
            note = (session.get("memory_note") or "").strip()
            svc.store.save_style_version(session_id, music_style_service.read(), note)
        return {"ok": True, "session_id": session_id}

    @router.post("/dj/session/{session_id}/interrupt")
    async def interrupt_session(
        session_id: str,
        payload: InterruptSessionRequest,
        svc: DJOrchestrator = Depends(get_orchestrator),
    ):
        session = svc.get_session_detail(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="session not found")
        result = await svc.interrupt_session(session_id, payload.run_id, payload.reason)
        return {"ok": True, **result}

    @router.post("/dj/session/{session_id}/playback-event")
    async def post_playback_event(
        session_id: str,
        payload: PlaybackEventRequest,
        svc: DJOrchestrator = Depends(get_orchestrator),
    ):
        session = svc.get_session_detail(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="session not found")
        data = payload.model_dump()
        data["session_id"] = session_id
        stored = svc.store.add_playback_event(session_id, data)
        if stored and payload.event_type == "song_ended":
            music_style_service.record_song_play(_music_style_session_summary(session), data)
        return {"ok": True, "stored": stored}

    @router.get("/history", response_model=list[SessionSummary])
    async def get_history(svc: DJOrchestrator = Depends(get_orchestrator)):
        rows = svc.store.list_sessions()
        output = []
        for row in rows:
            output.append(
                SessionSummary(
                    session_id=row["session_id"],
                    created_at=datetime.fromisoformat(row["created_at"]),
                    finished_at=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
                    turns=int(row["turns"]),
                    last_user_message=row["last_user_message"],
                )
            )
        return output

    @router.get("/history/{session_id}", response_model=SessionDetail)
    async def get_history_detail(session_id: str, svc: DJOrchestrator = Depends(get_orchestrator)):
        detail = svc.get_session_detail(session_id)
        if not detail:
            raise HTTPException(status_code=404, detail="session not found")
        return SessionDetail.model_validate(detail)

    @router.get("/music-style")
    async def get_music_style():
        return {"content": music_style_service.read()}

    @router.get("/me")
    async def get_me_panel(svc: DJOrchestrator = Depends(get_orchestrator)):
        history = []
        for row in svc.store.list_sessions(limit=20):
            session = svc.store.get_session(row["session_id"])
            if not session:
                continue
            songs = _session_songs(session)
            user_message = _session_user_message(session)
            if not user_message or _looks_corrupted_text(user_message):
                continue
            history.append(
                {
                    "session_id": session["session_id"],
                    "created_at": session["created_at"],
                    "user_message": user_message,
                    "songs": songs,
                }
            )
        style_profile = music_style_service.profile()
        return {
            "style_keywords": style_profile["keywords"],
            "style_profile": style_profile,
            "history": history,
        }

    @router.post("/music-style/update-confirmed")
    async def update_music_style(payload: MusicStyleUpdateRequest, svc: DJOrchestrator = Depends(get_orchestrator)):
        session = svc.get_session_detail(payload.session_id)
        if not session:
            raise HTTPException(status_code=404, detail="session not found")
        plan = session.get("plan") or {}
        note = (plan.get("memory_note") or "").strip()
        if payload.confirmed and note:
            current_style = music_style_service.read()
            updated = await svc.llm_service.rewrite_music_style(
                current_style=current_style,
                confirmed_note=note,
                session_summary=_music_style_session_summary(session),
            )
            updated = music_style_service.normalize(updated)
            if note not in updated:
                updated = music_style_service.add_confirmed_note(note, payload.session_id)
            else:
                music_style_service.update(updated)
            svc.store.save_style_version(payload.session_id, updated, note)
            return {"ok": True, "updated": True}
        return {"ok": True, "updated": False}

    return router

