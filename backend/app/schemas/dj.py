from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class DJMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str | None = None
    tts_preset: str = "radio_host"


class Candidate(BaseModel):
    rank: int
    title: str
    artist: str
    artist_aliases: list[str] = Field(default_factory=list)
    reason: str = ""
    year: int | None = None
    language: str | None = None


class DJScript(BaseModel):
    intro: str = ""
    outro: str = ""
    behavior_nudge: str = ""


class PlaylistSlot(BaseModel):
    position: int
    slot_intention: str
    selection_logic: str = ""
    candidates: list[Candidate] = Field(min_length=1)
    dj_script: DJScript


class FullPlan(BaseModel):
    opening_script: str = ""
    mood_reading: str
    surface_emotion: str
    deep_need: str
    mood_arc: str
    playlist: list[PlaylistSlot] = Field(default_factory=list)
    closing_script: str = ""
    memory_note: str = ""


class ReplacementSlots(BaseModel):
    replacement_slots: list[PlaylistSlot] = Field(min_length=1)


class InstantAckResult(BaseModel):
    intent: Literal["chat_only", "radio_request", "ambiguous"]
    reply: str = Field(min_length=1, max_length=180)


class LiveSpeech(BaseModel):
    type: Literal["speech"] = "speech"
    text: str
    audio_url: str | None = None
    tts_mode: Literal["azure", "web_speech"] = "web_speech"
    position: int | None = None
    role: Literal["opening", "intro", "outro", "closing"] = "intro"


class LiveSong(BaseModel):
    type: Literal["song"] = "song"
    title: str
    artist: str
    album: str | None = ""
    play_url: str
    page_url: str | None = None
    audio_url: str | None = None
    outchain_url: str | None = None
    playback_mode: Literal["audio_url", "netease_outchain", "search_entry"] = "search_entry"
    source: Literal["netease_api"] = "netease_api"
    catalog_source: Literal["local_library", "discovered_cache", "open_world"] = "open_world"
    position: int | None = None


class PlaybackBufferSlot(BaseModel):
    position: int
    status: Literal["ready", "failed"] = "ready"
    slot_intention: str = ""
    selected_song: dict
    speech_ready: bool = False
    song_ready: bool = False
    failed_candidates: list[dict] = Field(default_factory=list)
    entries: list[dict] = Field(default_factory=list)


class DJMessageResponse(BaseModel):
    session_id: str
    instant_reply: str
    mood_reading: str
    surface_emotion: str
    deep_need: str
    mood_arc: str
    closing_script: str = ""
    memory_note: str = ""
    live_queue: list[LiveSpeech | LiveSong]
    playback_buffer: list[PlaybackBufferSlot] = Field(default_factory=list)


class DJAckResponse(BaseModel):
    session_id: str
    run_id: str
    instant_reply: str
    intent: Literal["chat_only", "radio_request", "ambiguous"] = "radio_request"
    ack_audio_url: str | None = None
    ack_tts_mode: Literal["azure", "web_speech"] = "web_speech"
    state: Literal["ARRANGING", "IDLE"] = "ARRANGING"


class DJPlanReadyResponse(DJMessageResponse):
    run_id: str
    state: Literal["LIVE"] = "LIVE"


class SessionSummary(BaseModel):
    session_id: str
    created_at: datetime
    finished_at: datetime | None = None
    turns: int = 0
    last_user_message: str = ""


class SessionDetail(BaseModel):
    session_id: str
    created_at: datetime
    finished_at: datetime | None
    messages: list[dict]
    events: list[dict]
    playback_events: list[dict] = Field(default_factory=list)
    plan: dict | None = None


class FinishSessionRequest(BaseModel):
    remember_preference: bool = False


class InterruptSessionRequest(BaseModel):
    run_id: str | None = None
    reason: str = "user_interrupt"


class MusicStyleUpdateRequest(BaseModel):
    session_id: str
    confirmed: bool = True


class PlaybackEventRequest(BaseModel):
    event_type: Literal[
        "song_started",
        "song_ended",
        "song_error",
        "alternate_playback_used",
        "buffer_wait",
        "ambient_bridge",
        "speech_played",
    ]
    run_id: str | None = None
    position: int | None = None
    queue_index: int | None = None
    title: str = ""
    artist: str = ""
    text: str = ""
    playback_mode: str = ""
    reason: str = ""
    current_time: float | None = None
    duration: float | None = None
    alternate_mode: str = ""


class TTSPreviewRequest(BaseModel):
    text: str = Field(
        default="今晚的风有点轻，我先不急着把你带进热闹里。我们从第一首歌慢慢开始，像电台灯光刚刚亮起。",
        max_length=600,
    )
    presets: list[str] | None = None
