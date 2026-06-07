from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.providers.netease_music import NetEaseMusicProvider
from app.repositories.store import SQLiteStore
from app.schemas.dj import (
    DJAckResponse,
    DJPlanReadyResponse,
    FullPlan,
    LiveSong,
    LiveSpeech,
    PlaybackBufferSlot,
    PlaylistSlot,
)
from app.services.event_stream import SessionEventHub
from app.services.llm_service import LLMGenerationError, LLMService
from app.services.music_style_service import MusicStyleService
from app.services.song_library import SongLibrary
from app.services.tts_service import TTSService


class DJOrchestrator:
    def __init__(
        self,
        store: SQLiteStore,
        song_library: SongLibrary,
        llm_service: LLMService,
        netease_provider: NetEaseMusicProvider,
        tts_service: TTSService,
        music_style_service: MusicStyleService,
        event_hub: SessionEventHub,
        recent_dedupe_session_limit: int = 12,
        recent_dedupe_song_limit: int = 16,
    ) -> None:
        self.store = store
        self.song_library = song_library
        self.llm_service = llm_service
        self.netease_provider = netease_provider
        self.tts_service = tts_service
        self.music_style_service = music_style_service
        self.event_hub = event_hub
        self.recent_dedupe_session_limit = recent_dedupe_session_limit
        self.recent_dedupe_song_limit = recent_dedupe_song_limit
        self._plan_tasks: dict[str, asyncio.Task] = {}
        self._latest_run_id: dict[str, str] = {}
        self._task_lock = asyncio.Lock()

    async def start_message(
        self,
        message: str,
        session_id: str | None = None,
        tts_preset: str = "radio_host",
    ) -> DJAckResponse:
        sid = session_id or f"sess_{uuid.uuid4().hex[:12]}"
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        self.store.create_session(sid)
        if session_id:
            await self.interrupt_session(sid, reason="superseded_by_new_message")
        self.store.clear_plan(sid)
        self.store.add_message(sid, "user", message)
        current_time_context = self._current_time_context()
        session_for_ack = self.store.get_session(sid) or {}
        ack_history = self._llm_history(session_for_ack, current_run_id=run_id)

        try:
            ack_result = await self.llm_service.generate_instant_ack(
                message,
                history=ack_history,
                current_time_context=current_time_context,
            )
        except LLMGenerationError as exc:
            llm_payload = exc.event_payload()
            llm_payload.update({"session_id": sid, "run_id": run_id})
            self.store.add_event(sid, "llm_generation_failed", llm_payload)
            self.store.add_event(
                sid,
                "plan_failed",
                {
                    "session_id": sid,
                    "run_id": run_id,
                    "message": str(exc),
                    "stage": exc.stage,
                    "raw_input": exc.payload,
                    "raw_outputs": exc.raw_outputs,
                    "errors": exc.errors,
                },
            )
            raise
        instant_reply = ack_result.reply
        intent = ack_result.intent
        should_arrange_music = intent == "radio_request"
        self.store.add_message(sid, "assistant_ack", instant_reply)
        ack_tts = await self.tts_service.synthesize(instant_reply, preset=tts_preset)
        ack_resp = DJAckResponse(
            session_id=sid,
            run_id=run_id,
            instant_reply=instant_reply,
            intent=intent,
            ack_audio_url=ack_tts.get("audio_url"),
            ack_tts_mode=ack_tts.get("mode", "web_speech"),
            state="ARRANGING" if should_arrange_music else "IDLE",
        )
        self.store.add_event(
            sid,
            "ack_sent",
            {
                "run_id": run_id,
                "intent": intent,
                "instant_reply": instant_reply,
                "ack_audio_url": ack_resp.ack_audio_url,
                "ack_tts_mode": ack_resp.ack_tts_mode,
                "tts_preset": tts_preset,
            },
        )

        await self.event_hub.publish(sid, "ack", ack_resp.model_dump())
        if should_arrange_music:
            await self._schedule_plan_task(sid, run_id, message, instant_reply, tts_preset)
        return ack_resp

    async def interrupt_session(
        self,
        session_id: str,
        run_id: str | None = None,
        reason: str = "user_interrupt",
    ) -> dict[str, Any]:
        async with self._task_lock:
            latest_run_id = self._latest_run_id.get(session_id, "")
            target_run_id = run_id or latest_run_id
            task = self._plan_tasks.get(session_id)
            has_active_task = bool(task and not task.done())
            if has_active_task and (not run_id or run_id == latest_run_id):
                task.cancel()
                self._latest_run_id[session_id] = f"interrupted:{target_run_id}"
            should_record = has_active_task or bool(run_id)

        payload = {
            "session_id": session_id,
            "run_id": target_run_id,
            "reason": reason,
            "state": "INTERRUPTED",
        }
        if should_record:
            self.store.add_event(session_id, "run_interrupted", payload)
            await self.event_hub.publish(session_id, "run_interrupted", payload)
        return payload

    async def _schedule_plan_task(
        self,
        session_id: str,
        run_id: str,
        message: str,
        instant_reply: str,
        tts_preset: str,
    ) -> None:
        async with self._task_lock:
            old_task = self._plan_tasks.get(session_id)
            if old_task and not old_task.done():
                old_task.cancel()
            self._latest_run_id[session_id] = run_id
            task = asyncio.create_task(
                self._generate_plan(session_id, run_id, message, instant_reply, tts_preset)
            )
            self._plan_tasks[session_id] = task

    async def _generate_plan(
        self,
        session_id: str,
        run_id: str,
        message: str,
        instant_reply: str,
        tts_preset: str,
    ) -> None:
        try:
            plan_started_payload = {
                "session_id": session_id,
                "run_id": run_id,
                "message": message,
                "state": "ARRANGING",
            }
            self.store.add_event(session_id, "plan_started", plan_started_payload)
            await self.event_hub.publish(session_id, "plan_started", plan_started_payload)

            session = self.store.get_session(session_id) or {}
            history = self._llm_history(session, current_run_id=run_id)
            music_style = self.music_style_service.read()
            discovered_songs = self.netease_provider.discovered_songs()
            current_time_context = self._current_time_context()
            recently_played_songs = self._recently_played_songs(
                session_id,
                session_limit=self.recent_dedupe_session_limit,
                song_limit=self.recent_dedupe_song_limit,
            )
            self.store.add_event(
                session_id,
                "recent_dedupe_loaded",
                {"run_id": run_id, "songs": recently_played_songs},
            )
            first_plan = await self.llm_service.generate_first_slot_plan(
                user_input=message,
                history=history,
                music_style=music_style,
                songs=self.song_library.songs,
                discovered_songs=discovered_songs,
                recently_played_songs=recently_played_songs,
                current_time_context=current_time_context,
            )

            ready_by_position: dict[int, PlaybackBufferSlot] = {}
            opening_task = None
            await self._prepare_slots_for_streaming(
                session_id=session_id,
                run_id=run_id,
                plan=first_plan,
                slots=first_plan.playlist,
                user_input=message,
                history=history,
                music_style=music_style,
                tts_preset=tts_preset,
                ready_by_position=ready_by_position,
                opening_task=opening_task,
                phase="first_slot",
                recently_played_songs=recently_played_songs,
                current_time_context=current_time_context,
            )

            first_slot_context = self._slot_context(first_plan, ready_by_position, 1)
            staged_recent_songs = [first_slot_context.get("selected_song", {})] + recently_played_songs
            followup_plan = await self.llm_service.generate_followup_plan(
                user_input=message,
                history=history,
                music_style=music_style,
                songs=self.song_library.songs,
                first_slot_context=first_slot_context,
                discovered_songs=discovered_songs,
                recently_played_songs=staged_recent_songs,
                current_time_context=current_time_context,
            )
            await self._prepare_slots_for_streaming(
                session_id=session_id,
                run_id=run_id,
                plan=followup_plan,
                slots=followup_plan.playlist,
                user_input=message,
                history=history,
                music_style=music_style,
                tts_preset=tts_preset,
                ready_by_position=ready_by_position,
                opening_task=None,
                phase="followup",
                recently_played_songs=staged_recent_songs,
                current_time_context=current_time_context,
            )
            full_plan = self._merge_staged_plan(first_plan, followup_plan)
            live_queue: list[LiveSpeech | LiveSong] = []
            playback_buffer = [ready_by_position[position] for position in sorted(ready_by_position)]
            for slot in playback_buffer:
                live_queue.extend(self._entries_to_live_items(slot.entries))
            closing_entry = (
                await self._build_speech_entry(full_plan.closing_script, 999, "closing", tts_preset)
                if full_plan.closing_script.strip()
                else None
            )
            if closing_entry:
                live_queue.append(closing_entry)
                closing_payload = {
                    "session_id": session_id,
                    "run_id": run_id,
                    "queue_entries": [closing_entry.model_dump()],
                }
                self.store.add_event(session_id, "closing_ready", closing_payload)
                await self.event_hub.publish(session_id, "closing_ready", closing_payload)

            response = DJPlanReadyResponse(
                session_id=session_id,
                run_id=run_id,
                instant_reply=instant_reply,
                mood_reading=full_plan.mood_reading,
                surface_emotion=full_plan.surface_emotion,
                deep_need=full_plan.deep_need,
                mood_arc=full_plan.mood_arc,
                closing_script=full_plan.closing_script,
                memory_note=full_plan.memory_note,
                live_queue=live_queue,
                playback_buffer=playback_buffer,
                state="LIVE",
            )
            if self._latest_run_id.get(session_id) != run_id:
                return
            plan_record = full_plan.model_dump()
            plan_record["run_id"] = run_id
            plan_record["tts_preset"] = tts_preset
            plan_record["live_queue"] = [item.model_dump() for item in live_queue]
            plan_record["playback_buffer"] = [item.model_dump() for item in playback_buffer]
            self.store.update_plan(session_id, plan_record, full_plan.memory_note)
            self.store.add_event(
                session_id,
                "plan_ready",
                {
                    "run_id": run_id,
                    "mood_arc": full_plan.mood_arc,
                    "playlist_positions": len(full_plan.playlist),
                    "buffer_ready": len(playback_buffer),
                },
            )
            await self.event_hub.publish(
                session_id,
                "plan_ready",
                response.model_dump(),
            )
        except asyncio.CancelledError:
            raise
        except LLMGenerationError as exc:
            llm_payload = exc.event_payload()
            llm_payload.update({"session_id": session_id, "run_id": run_id})
            self.store.add_event(session_id, "llm_generation_failed", llm_payload)
            err_payload = {
                "session_id": session_id,
                "run_id": run_id,
                "message": str(exc),
                "stage": exc.stage,
                "raw_input": exc.payload,
                "raw_outputs": exc.raw_outputs,
                "errors": exc.errors,
            }
            self.store.add_event(session_id, "plan_failed", err_payload)
            await self.event_hub.publish(session_id, "plan_failed", err_payload)
        except Exception as exc:
            err_payload = {"session_id": session_id, "run_id": run_id, "message": str(exc)}
            self.store.add_event(session_id, "plan_failed", err_payload)
            await self.event_hub.publish(session_id, "plan_failed", err_payload)

    async def _build_playback_buffer(
        self,
        session_id: str,
        run_id: str,
        plan: FullPlan,
        user_input: str,
        history: list[dict[str, str]],
        music_style: str,
        tts_preset: str,
        recently_played_songs: list[dict[str, Any]],
        current_time_context: dict[str, Any],
    ) -> tuple[list[LiveSpeech | LiveSong], list[PlaybackBufferSlot]]:
        ready_by_position: dict[int, PlaybackBufferSlot] = {}
        opening_task = (
            asyncio.create_task(self._build_speech_entry(plan.opening_script, 0, "opening", tts_preset))
            if plan.opening_script.strip()
            else None
        )
        closing_task = (
            asyncio.create_task(self._build_speech_entry(plan.closing_script, 999, "closing", tts_preset))
            if plan.closing_script.strip()
            else None
        )

        skeleton_payload = {
            "session_id": session_id,
            "run_id": run_id,
            "mood_reading": plan.mood_reading,
            "surface_emotion": plan.surface_emotion,
            "deep_need": plan.deep_need,
            "mood_arc": plan.mood_arc,
            "positions": [slot.position for slot in plan.playlist],
        }
        self.store.add_event(session_id, "plan_skeleton_ready", skeleton_payload)
        await self.event_hub.publish(session_id, "plan_skeleton_ready", skeleton_payload)

        validation_results = await self._stream_validation_phase(
            session_id=session_id,
            run_id=run_id,
            slots=plan.playlist,
            tts_preset=tts_preset,
            ready_by_position=ready_by_position,
            opening_task=opening_task,
            phase="initial",
            user_input=user_input,
            mood_arc=plan.mood_arc,
            recently_played_songs=recently_played_songs,
            current_time_context=current_time_context,
        )
        failed_results = [result for result in validation_results if result["status"] == "failed"]

        if failed_results:
            await self._reselect_failed_slots(
                session_id=session_id,
                run_id=run_id,
                plan=plan,
                failed_results=failed_results,
                user_input=user_input,
                history=history,
                music_style=music_style,
                validation_results=validation_results,
                recently_played_songs=recently_played_songs,
                current_time_context=current_time_context,
            )
            reselected_positions = {result["slot"].position for result in failed_results}
            reselected_slots = [slot for slot in plan.playlist if slot.position in reselected_positions]
            reselected_results = await self._stream_validation_phase(
                session_id=session_id,
                run_id=run_id,
                slots=reselected_slots,
                tts_preset=tts_preset,
                ready_by_position=ready_by_position,
                opening_task=opening_task,
                phase="reselected",
                user_input=user_input,
                mood_arc=plan.mood_arc,
                recently_played_songs=recently_played_songs,
                current_time_context=current_time_context,
            )
            validation_results = [
                result for result in validation_results if result["slot"].position not in reselected_positions
            ] + reselected_results

        unresolved = [result for result in validation_results if result["status"] == "failed"]
        if unresolved:
            detail = ", ".join(f"position {item['slot'].position}" for item in unresolved)
            raise RuntimeError(f"歌曲验证失败，无法准备播放缓冲区：{detail}")

        live_queue: list[LiveSpeech | LiveSong] = []
        opening_entry = await opening_task if opening_task else None
        if opening_entry:
            live_queue.append(opening_entry)
        buffer_slots = [ready_by_position[position] for position in sorted(ready_by_position)]
        for slot in buffer_slots:
            live_queue.extend(self._entries_to_live_items(slot.entries))
        closing_entry = await closing_task if closing_task else None
        if closing_entry:
            live_queue.append(closing_entry)
            closing_payload = {
                "session_id": session_id,
                "run_id": run_id,
                "queue_entries": [closing_entry.model_dump()],
            }
            self.store.add_event(session_id, "closing_ready", closing_payload)
            await self.event_hub.publish(session_id, "closing_ready", closing_payload)

        self.store.add_event(
            session_id,
            "buffer_ready",
            {
                "run_id": run_id,
                "ready_positions": [slot.position for slot in buffer_slots],
                "queue_items": len(live_queue),
            },
        )
        await self.event_hub.publish(
            session_id,
            "buffer_ready",
            {
                "session_id": session_id,
                "run_id": run_id,
                "ready_positions": [slot.position for slot in buffer_slots],
            },
        )
        return live_queue, list(buffer_slots)

    async def _prepare_slots_for_streaming(
        self,
        session_id: str,
        run_id: str,
        plan: FullPlan,
        slots: list[PlaylistSlot],
        user_input: str,
        history: list[dict[str, str]],
        music_style: str,
        tts_preset: str,
        ready_by_position: dict[int, PlaybackBufferSlot],
        opening_task: asyncio.Task | None,
        phase: str,
        recently_played_songs: list[dict[str, Any]],
        current_time_context: dict[str, Any],
    ) -> list[dict[str, Any]]:
        skeleton_payload = {
            "session_id": session_id,
            "run_id": run_id,
            "phase": phase,
            "mood_reading": plan.mood_reading,
            "surface_emotion": plan.surface_emotion,
            "deep_need": plan.deep_need,
            "mood_arc": plan.mood_arc,
            "positions": [slot.position for slot in slots],
        }
        self.store.add_event(session_id, "plan_skeleton_ready", skeleton_payload)
        await self.event_hub.publish(session_id, "plan_skeleton_ready", skeleton_payload)

        validation_results = await self._stream_validation_phase(
            session_id=session_id,
            run_id=run_id,
            slots=slots,
            tts_preset=tts_preset,
            ready_by_position=ready_by_position,
            opening_task=opening_task,
            phase=phase,
            user_input=user_input,
            mood_arc=plan.mood_arc,
            recently_played_songs=recently_played_songs,
            current_time_context=current_time_context,
        )
        failed_results = [result for result in validation_results if result["status"] == "failed"]
        if failed_results:
            await self._reselect_failed_slots(
                session_id=session_id,
                run_id=run_id,
                plan=plan,
                failed_results=failed_results,
                user_input=user_input,
                history=history,
                music_style=music_style,
                validation_results=validation_results,
                recently_played_songs=recently_played_songs,
                current_time_context=current_time_context,
            )
            reselected_positions = {result["slot"].position for result in failed_results}
            reselected_slots = [slot for slot in plan.playlist if slot.position in reselected_positions]
            reselected_results = await self._stream_validation_phase(
                session_id=session_id,
                run_id=run_id,
                slots=reselected_slots,
                tts_preset=tts_preset,
                ready_by_position=ready_by_position,
                opening_task=opening_task,
                phase=f"{phase}_reselected",
                user_input=user_input,
                mood_arc=plan.mood_arc,
                recently_played_songs=recently_played_songs,
                current_time_context=current_time_context,
            )
            validation_results = [
                result for result in validation_results if result["slot"].position not in reselected_positions
            ] + reselected_results

        unresolved = [result for result in validation_results if result["status"] == "failed"]
        if unresolved:
            detail = ", ".join(f"position {item['slot'].position}" for item in unresolved)
            raise RuntimeError(f"song validation failed for staged slots: {detail}")
        return validation_results

    def _slot_context(
        self,
        plan: FullPlan,
        ready_by_position: dict[int, PlaybackBufferSlot],
        position: int,
    ) -> dict[str, Any]:
        slot = next((item for item in plan.playlist if item.position == position), None)
        buffer_slot = ready_by_position.get(position)
        return {
            "position": position,
            "slot_intention": slot.slot_intention if slot else "",
            "selection_logic": slot.selection_logic if slot else "",
            "dj_script": slot.dj_script.model_dump() if slot else {},
            "selected_song": (buffer_slot.selected_song if buffer_slot else {}),
        }

    def _merge_staged_plan(self, first_plan: FullPlan, followup_plan: FullPlan) -> FullPlan:
        return FullPlan(
            opening_script="",
            mood_reading=followup_plan.mood_reading or first_plan.mood_reading,
            surface_emotion=followup_plan.surface_emotion or first_plan.surface_emotion,
            deep_need=followup_plan.deep_need or first_plan.deep_need,
            mood_arc=followup_plan.mood_arc or first_plan.mood_arc,
            playlist=[*first_plan.playlist, *followup_plan.playlist],
            closing_script=followup_plan.closing_script,
            memory_note=followup_plan.memory_note,
        )

    async def _stream_validation_phase(
        self,
        session_id: str,
        run_id: str,
        slots: list[PlaylistSlot],
        tts_preset: str,
        ready_by_position: dict[int, PlaybackBufferSlot],
        opening_task: asyncio.Task | None,
        phase: str,
        user_input: str,
        mood_arc: str,
        recently_played_songs: list[dict[str, Any]],
        current_time_context: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if not slots:
            return []

        validation_payload = {
            "session_id": session_id,
            "run_id": run_id,
            "slot_count": len(slots),
            "phase": phase,
        }
        self.store.add_event(session_id, "validation_started", validation_payload)
        await self.event_hub.publish(session_id, "validation_started", validation_payload)

        result_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        async def validate(slot: PlaylistSlot) -> None:
            result = await self._validate_slot_candidates(
                session_id,
                run_id,
                slot,
                phase,
                recently_played_songs=recently_played_songs,
            )
            await result_queue.put(result)

        tasks = [asyncio.create_task(validate(slot)) for slot in slots]
        results: list[dict[str, Any]] = []
        try:
            for _ in tasks:
                result = await result_queue.get()
                results.append(result)
                if result["status"] != "ready":
                    continue

                buffer_slot = await self._build_buffer_slot(
                session_id=session_id,
                result=result,
                tts_preset=tts_preset,
                user_input=user_input,
                mood_arc=mood_arc,
                run_id=run_id,
                current_time_context=current_time_context,
            )
                ready_by_position[buffer_slot.position] = buffer_slot
                queue_entries: list[dict[str, Any]] = []
                if buffer_slot.position == 1 and opening_task:
                    opening_entry = await opening_task
                    queue_entries.append(opening_entry.model_dump())
                queue_entries.extend(buffer_slot.entries)
                payload = {
                    "session_id": session_id,
                    "run_id": run_id,
                    "phase": phase,
                    "position": buffer_slot.position,
                    "buffer_slot": buffer_slot.model_dump(),
                    "queue_entries": queue_entries,
                    "ready_positions": sorted(ready_by_position),
                }
                self.store.add_event(session_id, "slot_ready", payload)
                await self.event_hub.publish(session_id, "slot_ready", payload)
        finally:
            await asyncio.gather(*tasks, return_exceptions=True)
        return results

    async def _build_speech_entry(
        self,
        text: str,
        position: int,
        role: str,
        tts_preset: str,
    ) -> LiveSpeech:
        speech_tts = await self.tts_service.synthesize(text, preset=tts_preset)
        return LiveSpeech(
            text=text,
            audio_url=speech_tts.get("audio_url"),
            tts_mode=speech_tts.get("mode", "web_speech"),
            position=position,
            role=role,
        )

    async def _validate_plan_slots_parallel(
        self,
        session_id: str,
        run_id: str,
        slots: list[PlaylistSlot],
        event_prefix: str = "initial",
    ) -> list[dict[str, Any]]:
        await self.event_hub.publish(
            session_id,
            "validation_started",
            {"session_id": session_id, "run_id": run_id, "slot_count": len(slots), "phase": event_prefix},
        )
        return await asyncio.gather(
            *[
                self._validate_slot_candidates(session_id, run_id, slot, event_prefix, recently_played_songs=[])
                for slot in slots
            ]
        )

    async def _validate_slot_candidates(
        self,
        session_id: str,
        run_id: str,
        slot: PlaylistSlot,
        phase: str,
        recently_played_songs: list[dict[str, Any]],
    ) -> dict[str, Any]:
        failed_candidates: list[dict[str, Any]] = []
        final_entry: dict[str, Any] | None = None
        selected_candidate: dict[str, Any] | None = None
        recent_keys = self._song_key_set(recently_played_songs)
        ranked_candidates = sorted(slot.candidates, key=lambda x: x.rank)
        candidates_to_try = []
        for cand in ranked_candidates:
            if self._song_key(cand.title, cand.artist) in recent_keys:
                failed_candidates.append(
                    {
                        "rank": cand.rank,
                        "title": cand.title,
                        "artist": cand.artist,
                        "catalog_source": "recent_history",
                        "reason": "recently_played_skipped",
                    }
                )
            else:
                candidates_to_try.append(cand)

        for cand in candidates_to_try:
            library_song = self.song_library.find_song(cand.title, cand.artist)
            catalog_source = self._candidate_catalog_source(cand.title, cand.artist, bool(library_song))
            candidate_song = library_song or {
                "id": f"open::{cand.title}::{cand.artist}",
                "title": cand.title,
                "artist": cand.artist,
                "artist_aliases": cand.artist_aliases,
                "album": "",
            }
            if library_song and cand.artist_aliases:
                candidate_song = {**library_song, "artist_aliases": cand.artist_aliases}

            entry = await self._resolve_playback_entry(candidate_song)
            if entry.get("playable"):
                final_entry = {**entry, "catalog_source": catalog_source}
                selected_candidate = {
                    "rank": cand.rank,
                    "title": final_entry["title"],
                    "artist": final_entry["artist"],
                    "album": final_entry.get("album", ""),
                    "candidate_title": cand.title,
                    "candidate_artist": cand.artist,
                    "candidate_artist_aliases": cand.artist_aliases,
                    "catalog_source": catalog_source,
                    "song_id": final_entry.get("song_id", ""),
                }
                break

            failed_candidates.append(
                {
                    "rank": cand.rank,
                        "title": cand.title,
                        "artist": cand.artist,
                        "artist_aliases": cand.artist_aliases,
                        "catalog_source": catalog_source,
                        "reason": entry.get("verification") or "no_playback_entry",
                    }
            )

        result = {
            "status": "ready" if final_entry else "failed",
            "slot": slot,
            "selected_candidate": selected_candidate,
            "entry": final_entry,
            "failed_candidates": failed_candidates,
        }
        payload = {
            "run_id": run_id,
            "phase": phase,
            "position": slot.position,
            "status": result["status"],
            "selected_candidate": selected_candidate,
            "failed_candidates": failed_candidates,
        }
        self.store.add_event(session_id, "slot_validated", payload)
        await self.event_hub.publish(session_id, "slot_validated", payload)
        return result


    def _llm_history(self, session: dict[str, Any], current_run_id: str) -> list[dict[str, str]]:
        history = [{"role": m["role"], "content": m["content"]} for m in session.get("messages", [])]
        context = self._experienced_context(session, current_run_id)
        if context:
            history.append(
                {
                    "role": "context",
                    "content": json.dumps(context, ensure_ascii=False),
                }
            )
        return history

    def _experienced_context(self, session: dict[str, Any], current_run_id: str) -> dict[str, Any]:
        playback_events = session.get("playback_events") or []
        session_events = session.get("events") or []
        experienced: dict[tuple[str, str], dict[str, Any]] = {}
        spoken: list[dict[str, Any]] = []

        for event in playback_events:
            payload = event.get("payload") or {}
            run_id = str(payload.get("run_id", ""))
            if run_id == current_run_id:
                continue
            event_type = event.get("event_type") or payload.get("event_type")
            if event_type in {"song_started", "song_ended"}:
                title = str(payload.get("title", "")).strip()
                artist = str(payload.get("artist", "")).strip()
                if not title:
                    continue
                key = self._song_key(title, artist)
                experienced[key] = {
                    "title": title,
                    "artist": artist,
                    "position": payload.get("position"),
                    "run_id": run_id,
                    "status": "completed" if event_type == "song_ended" else "started_or_partial",
                }
            elif event_type == "speech_played":
                text = str(payload.get("text", "")).strip()
                if text:
                    spoken.append(
                        {
                            "text": text[:220],
                            "position": payload.get("position"),
                            "role": payload.get("reason") or "speech",
                            "run_id": run_id,
                        }
                    )

        generated: dict[tuple[str, str], dict[str, Any]] = {}
        interruptions: list[dict[str, Any]] = []
        for event in session_events:
            payload = event.get("payload") or {}
            run_id = str(payload.get("run_id", ""))
            event_type = event.get("event_type")
            if run_id == current_run_id:
                continue
            if event_type == "run_interrupted":
                interruptions.append(
                    {
                        "run_id": run_id,
                        "reason": payload.get("reason", ""),
                        "state": payload.get("state", "INTERRUPTED"),
                    }
                )
            if event_type != "slot_ready":
                continue
            for item in payload.get("queue_entries") or []:
                if item.get("type") != "song":
                    continue
                title = str(item.get("title", "")).strip()
                artist = str(item.get("artist", "")).strip()
                if not title:
                    continue
                key = self._song_key(title, artist)
                if key in experienced:
                    continue
                generated[key] = {
                    "title": title,
                    "artist": artist,
                    "position": item.get("position"),
                    "run_id": run_id,
                }

        if not experienced and not spoken and not generated and not interruptions:
            return {}

        return {
            "note": (
                "Use this only as continuity context. The latest user_input has priority. "
                "experienced songs/speech happened for the user; generated_but_unplayed did not happen and is only a weak anti-repetition reference."
            ),
            "interruption": interruptions[-1:] or [],
            "experienced_songs": list(experienced.values())[-8:],
            "spoken_dj_lines": spoken[-6:],
            "generated_but_unplayed_songs": list(generated.values())[-8:],
        }

    def _recently_played_songs(
        self,
        current_session_id: str,
        session_limit: int = 12,
        song_limit: int = 16,
    ) -> list[dict[str, Any]]:
        songs: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        def add_song(raw: dict[str, Any]) -> None:
            title = str(raw.get("title", "")).strip()
            artist = str(raw.get("artist", "")).strip()
            key = self._song_key(title, artist)
            if not title or key in seen:
                return
            seen.add(key)
            songs.append(
                {
                    "title": title,
                    "artist": artist,
                    "album": str(raw.get("album", "")).strip(),
                    "song_id": str(raw.get("song_id", "")).strip(),
                    "source": str(raw.get("source", raw.get("catalog_source", ""))).strip(),
                }
            )

        for row in self.store.list_sessions(limit=session_limit):
            session = self.store.get_session(row["session_id"]) or {}
            playback_added = 0
            for event in reversed(session.get("playback_events", [])):
                event_type = event.get("event_type")
                if event_type in {"song_ended", "song_started"}:
                    add_song(event.get("payload") or {})
                    playback_added += 1
                    if len(songs) >= song_limit:
                        return songs
            if playback_added == 0 and session.get("finished_at"):
                plan = session.get("plan") or {}
                for item in reversed(plan.get("live_queue", []) or []):
                    if item.get("type") == "song":
                        add_song(item)
                        if len(songs) >= song_limit:
                            return songs
        return songs

    def _current_time_context(self) -> dict[str, Any]:
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        hour = now.hour
        if 5 <= hour < 11:
            period = "morning"
            zh_period = "早上"
            allowed_greetings = ["早安", "早上好"]
            forbidden_time_phrases = ["午安", "下午好", "晚上好", "今晚", "晚安", "夜里", "深夜"]
        elif 11 <= hour < 14:
            period = "noon"
            zh_period = "中午"
            allowed_greetings = ["午安", "中午好"]
            forbidden_time_phrases = ["早安", "早上好", "下午好", "晚上好", "今晚", "晚安", "夜里", "深夜"]
        elif 14 <= hour < 18:
            period = "afternoon"
            zh_period = "下午"
            allowed_greetings = ["下午好"]
            forbidden_time_phrases = ["早安", "早上好", "午安", "晚上好", "今晚", "晚安", "夜里", "深夜"]
        elif 18 <= hour < 23:
            period = "evening"
            zh_period = "晚上"
            allowed_greetings = ["晚上好", "今晚"]
            forbidden_time_phrases = ["早安", "早上好", "午安", "下午好"]
        else:
            period = "late_night"
            zh_period = "深夜"
            allowed_greetings = ["夜里", "深夜"]
            forbidden_time_phrases = ["早安", "早上好", "午安", "下午好", "晚上好"]
        return {
            "timezone": "Asia/Shanghai",
            "iso": now.isoformat(timespec="seconds"),
            "date": now.strftime("%Y-%m-%d"),
            "time": now.strftime("%H:%M"),
            "weekday": now.strftime("%A"),
            "period": period,
            "zh_period": zh_period,
            "allowed_time_phrases": allowed_greetings,
            "forbidden_time_phrases": forbidden_time_phrases,
            "rule": "DJ scripts and instant replies must match this time. Use allowed_time_phrases only when natural; avoid forbidden_time_phrases.",
        }

    def _song_key_set(self, songs: list[dict[str, Any]]) -> set[tuple[str, str]]:
        return {self._song_key(str(song.get("title", "")), str(song.get("artist", ""))) for song in songs}

    def _song_key(self, title: str, artist: str) -> tuple[str, str]:
        return (title.strip().lower(), artist.strip().lower())

    def _candidate_catalog_source(self, title: str, artist: str, in_local_library: bool) -> str:
        if in_local_library:
            return "local_library"
        target = (title.strip().lower(), artist.strip().lower())
        for song in self.netease_provider.discovered_songs(limit=500):
            if (song.get("title", "").strip().lower(), song.get("artist", "").strip().lower()) == target:
                return "discovered_cache"
        return "open_world"

    async def _resolve_playback_entry(self, library_song: dict[str, Any]) -> dict[str, Any]:
        netease_entry = await self.netease_provider.get_playback_entry(library_song)
        if netease_entry.get("playback_mode") == "audio_url" and netease_entry.get("audio_url"):
            return netease_entry
        return {
            **netease_entry,
            "playable": False,
            "verification": netease_entry.get("audio_verification")
            or netease_entry.get("verification")
            or "netease_audio_url_unavailable",
        }

    async def _reselect_failed_slots(
        self,
        session_id: str,
        run_id: str,
        plan: FullPlan,
        failed_results: list[dict[str, Any]],
        user_input: str,
        history: list[dict[str, str]],
        music_style: str,
        validation_results: list[dict[str, Any]],
        recently_played_songs: list[dict[str, Any]],
        current_time_context: dict[str, Any],
    ) -> None:
        already_selected = [
            result["selected_candidate"]
            for result in validation_results
            if result.get("selected_candidate")
        ]
        failed_slots = []
        for result in failed_results:
            slot: PlaylistSlot = result["slot"]
            failed_slots.append(
                {
                    "position": slot.position,
                    "slot_intention": slot.slot_intention,
                    "selection_logic": slot.selection_logic,
                    "dj_script": slot.dj_script.model_dump(),
                    "rejected_candidates": result["failed_candidates"],
                }
            )

        payload = {
            "run_id": run_id,
            "failed_positions": [slot["position"] for slot in failed_slots],
            "failed_slots": failed_slots,
        }
        self.store.add_event(session_id, "reselect_started", payload)
        await self.event_hub.publish(session_id, "reselect_started", payload)

        replacements = await self.llm_service.generate_replacement_slots(
            user_input=user_input,
            history=history,
            music_style=music_style,
            songs=self.song_library.songs,
            failed_slots=failed_slots,
            already_selected_songs=already_selected,
            discovered_songs=self.netease_provider.discovered_songs(),
            recently_played_songs=recently_played_songs,
            current_time_context=current_time_context,
        )
        replacement_by_position = {slot.position: slot for slot in replacements}
        missing_failed_slots = [
            slot for slot in failed_slots if slot["position"] not in replacement_by_position
        ]
        if missing_failed_slots:
            missing_positions = [slot["position"] for slot in missing_failed_slots]
            raise RuntimeError(f"LLM reselect missed failed positions: {missing_positions}")
        plan.playlist = [
            replacement_by_position.get(slot.position, slot)
            for slot in plan.playlist
        ]
        self.store.add_event(
            session_id,
            "reselect_ready",
            {
                "run_id": run_id,
                "replaced_positions": sorted(replacement_by_position),
            },
        )
        await self.event_hub.publish(
            session_id,
            "reselect_ready",
            {
                "session_id": session_id,
                "run_id": run_id,
                "replaced_positions": sorted(replacement_by_position),
            },
        )

    async def _build_buffer_slot(
        self,
        session_id: str,
        result: dict[str, Any],
        tts_preset: str,
        user_input: str,
        mood_arc: str,
        run_id: str,
        current_time_context: dict[str, Any],
    ) -> PlaybackBufferSlot:
        slot: PlaylistSlot = result["slot"]
        final_entry = result["entry"]
        if self._script_needs_alignment(slot, result):
            original_script = slot.dj_script.model_dump()
            rejected_or_other_candidates = self._rejected_or_other_candidates(slot, result)
            slot.dj_script = await self.llm_service.align_dj_script_to_song(
                user_input=user_input,
                mood_arc=mood_arc,
                slot=slot,
                selected_song=final_entry,
                rejected_or_other_candidates=rejected_or_other_candidates,
                current_time_context=current_time_context,
            )
            self.store.add_event(
                session_id,
                "dj_script_aligned",
                {
                    "run_id": run_id,
                    "position": slot.position,
                    "selected_song": {
                        "title": final_entry.get("title", ""),
                        "artist": final_entry.get("artist", ""),
                        "album": final_entry.get("album", ""),
                    },
                    "original_script": original_script,
                    "aligned_script": slot.dj_script.model_dump(),
                },
            )
        intro_task = (
            asyncio.create_task(self.tts_service.synthesize(slot.dj_script.intro, preset=tts_preset))
            if slot.dj_script.intro.strip()
            else None
        )
        intro_tts = await intro_task if intro_task else None

        entries: list[dict[str, Any]] = []
        if slot.dj_script.intro.strip():
            entries.append(
                LiveSpeech(
                    text=slot.dj_script.intro,
                    audio_url=(intro_tts or {}).get("audio_url"),
                    tts_mode=(intro_tts or {}).get("mode", "web_speech"),
                    position=slot.position,
                    role="intro",
                ).model_dump()
            )
        entries.append(
            LiveSong(
                title=final_entry["title"],
                artist=final_entry["artist"],
                album=final_entry.get("album", ""),
                play_url=final_entry["play_url"],
                page_url=final_entry.get("page_url"),
                audio_url=final_entry.get("audio_url"),
                outchain_url=final_entry.get("outchain_url"),
                playback_mode=final_entry.get("playback_mode", "search_entry"),
                source=final_entry.get("source", "netease_api"),
                catalog_source=final_entry.get("catalog_source", "open_world"),
                position=slot.position,
            ).model_dump()
        )
        self.store.add_event(session_id, "song_enqueued", final_entry)
        return PlaybackBufferSlot(
            position=slot.position,
            status="ready",
            slot_intention=slot.slot_intention,
            selected_song={
                "title": final_entry["title"],
                "artist": final_entry["artist"],
                "album": final_entry.get("album", ""),
                "play_url": final_entry["play_url"],
                "page_url": final_entry.get("page_url"),
                "audio_url": final_entry.get("audio_url"),
                "outchain_url": final_entry.get("outchain_url"),
                "playback_mode": final_entry.get("playback_mode", "search_entry"),
                "source": final_entry.get("source", "netease_api"),
                "catalog_source": final_entry.get("catalog_source", "open_world"),
                "song_id": final_entry.get("song_id", ""),
            },
            speech_ready=all(
                item["type"] != "speech" or item.get("audio_url") or item.get("tts_mode") == "web_speech"
                for item in entries
            ),
            song_ready=bool(final_entry.get("play_url")),
            failed_candidates=result["failed_candidates"],
            entries=entries,
        )

    def _script_needs_alignment(self, slot: PlaylistSlot, result: dict[str, Any]) -> bool:
        selected_candidate = result.get("selected_candidate") or {}
        if selected_candidate.get("rank") != 1:
            return True
        if selected_candidate.get("catalog_source") == "open_world":
            return True
        candidate_title = str(selected_candidate.get("candidate_title", "")).strip()
        candidate_artist = str(selected_candidate.get("candidate_artist", "")).strip()
        selected_title = str(selected_candidate.get("title", "")).strip()
        selected_artist = str(selected_candidate.get("artist", "")).strip()
        if candidate_title and candidate_title != selected_title:
            return True
        if candidate_artist and candidate_artist != selected_artist:
            return True

        script_text = (
            f"{slot.dj_script.intro}\n"
            f"{slot.dj_script.outro}\n"
            f"{slot.dj_script.behavior_nudge}"
        )
        for candidate in slot.candidates:
            title = candidate.title.strip()
            artist = candidate.artist.strip()
            if title and title != selected_title and title in script_text:
                return True
            if artist and artist != selected_artist and artist in script_text:
                return True
        return False

    def _rejected_or_other_candidates(
        self,
        slot: PlaylistSlot,
        result: dict[str, Any],
    ) -> list[dict[str, Any]]:
        selected_candidate = result.get("selected_candidate") or {}
        selected_title = str(selected_candidate.get("title", "")).strip().lower()
        selected_artist = str(selected_candidate.get("artist", "")).strip().lower()
        output: list[dict[str, Any]] = []
        for candidate in slot.candidates:
            title = candidate.title.strip()
            artist = candidate.artist.strip()
            if title.lower() == selected_title and artist.lower() == selected_artist:
                continue
            output.append(
                {
                    "rank": candidate.rank,
                    "title": title,
                    "artist": artist,
                    "reason": candidate.reason,
                }
            )
        for failed in result.get("failed_candidates", []):
            key = (
                str(failed.get("title", "")).strip(),
                str(failed.get("artist", "")).strip(),
            )
            if key[0].lower() == selected_title and key[1].lower() == selected_artist:
                continue
            if not any(item["title"] == key[0] and item["artist"] == key[1] for item in output):
                output.append(failed)
        return output

    def _entries_to_live_items(self, entries: list[dict[str, Any]]) -> list[LiveSpeech | LiveSong]:
        output: list[LiveSpeech | LiveSong] = []
        for item in entries:
            if item.get("type") == "speech":
                output.append(LiveSpeech.model_validate(item))
            elif item.get("type") == "song":
                output.append(LiveSong.model_validate(item))
        return output

    def get_session_detail(self, session_id: str) -> dict[str, Any] | None:
        session = self.store.get_session(session_id)
        if not session:
            return None
        return {
            **session,
            "created_at": datetime.fromisoformat(session["created_at"]),
            "finished_at": datetime.fromisoformat(session["finished_at"]) if session["finished_at"] else None,
        }
