from __future__ import annotations

import json
import re
from typing import Any

import httpx
from pydantic import ValidationError

from app.schemas.dj import Candidate, DJScript, FullPlan, InstantAckResult, PlaylistSlot, ReplacementSlots


class LLMGenerationError(RuntimeError):
    def __init__(
        self,
        stage: str,
        message: str,
        payload: dict[str, Any] | None = None,
        raw_outputs: list[str] | None = None,
        errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.payload = payload or {}
        self.raw_outputs = raw_outputs or []
        self.errors = errors or []

    def event_payload(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "message": str(self),
            "raw_input": self.payload,
            "raw_outputs": self.raw_outputs,
            "errors": self.errors,
        }


INSTANT_SYSTEM_PROMPT = """
你是私人 AI DJ 电台的主持人，请用中文判断用户这句话是否要开始一段电台。

Output ONLY valid JSON with this exact schema:
{
  "intent": "chat_only" | "radio_request" | "ambiguous",
  "reply": string
}

Intent policy:
1) radio_request: 用户明确想听歌、点歌、让你安排音乐、说“放几首/选一首/想听某歌手或某种歌”等。
2) chat_only: 用户只是在打招呼、闲聊、问你是谁、测试系统、说一句不需要音乐承接的话。
3) ambiguous: 用户表达了情绪、场景或故事，但没有明确说要听歌；这时不要启动电台，先接住并轻轻询问是否要安排音乐。
4) 语义判断完全由你完成。不要依赖关键词硬套；结合 history、user_input 和上下文判断。

Reply policy:
1) reply 是一句 DJ 口吻的即时回复，18-60 个中文字符，最多一句话，不分段。
2) radio_request 的 reply 要接住用户并自然引出“我来安排”，但不要说已经生成歌单。
3) chat_only 的 reply 要像真实 DJ 聊天，可以邀请用户继续说，但不要主动开始选歌。
4) ambiguous 的 reply 要先接住情绪，再轻轻追问要不要安排几首歌。
5) 必须匹配 current_time_context 的当前时段；不要说不合时宜的早安、午安、今晚、晚安、夜里、深夜等词。
6) 不要说系统术语，比如“调用模型”“生成歌单”“验证歌曲”“SSE”。
7) 输出 JSON only，不要 markdown，不要解释。
"""


FULLPLAN_SYSTEM_PROMPT = """
You are the planner for a private AI DJ radio.
You are not a tag-matching recommendation engine. You are a radio DJ who listens to the user's story, senses the emotional need underneath it, and chooses songs that can hold that emotion. The user may not know the songs yet; discovery is welcome.

Output ONLY valid JSON with this exact schema:
{
  "opening_script": string,
  "mood_reading": string,
  "surface_emotion": string,
  "deep_need": string,
  "mood_arc": string,
  "playlist": [
    {
      "position": int,
      "slot_intention": string,
      "selection_logic": string,
      "candidates": [
        {
          "rank": int,
          "title": string,
          "artist": string,
          "artist_aliases": [string],
          "reason": string,
          "year": int|null,
          "language": string|null
        }
      ],
      "dj_script": {
        "intro": string,
        "outro": string,
        "behavior_nudge": string
      }
    }
  ],
  "closing_script": string,
  "memory_note": string
}

Song selection principles:
1) known_songs is only a small familiarity reference from the user's local/listened library. It is NOT the main candidate source and NOT a whitelist.
2) The user wants more songs and artists outside known_songs. Prefer open-world real songs and diverse artists unless the user explicitly requests familiar songs.
3) Prefer emotional precision over familiarity. It is okay to recommend songs the user may not have heard if they fit the story.
4) Include 3 to 5 candidates for each position. Mix a little familiarity with open-world discovery, but do not overuse known_songs.
5) The number of playlist slots must be inferred from user_input. If the user asks for one song, output exactly one song. If the user does not specify a count, choose the natural count for the radio moment.
6) Do not fabricate impossible-looking songs. Use real released songs and real artists to the best of your knowledge.
7) The backend will verify NetEase availability. If a candidate fails, later candidates may be used.
8) Avoid recently_played_songs across all candidates, unless the user explicitly asks to hear that exact song again.
9) Use current_time_context when writing spoken scripts. Do not use morning/noon/evening/night greetings unless they match the provided current period.
10) If the user explicitly asks for a singer, song, language, era, or style, infer that intent from user_input and honor it before diversity or discovery.
11) Treat an explicit named-singer request as the user's primary intent. If you know real names, stage names, or platform aliases for that artist, put them in artist_aliases; do not rely on backend alias knowledge.

DJ writing principles:
1) The final spoken scripts must sound like a human radio DJ, not a recommendation explanation.
2) Do not say "because this song matches your mood" or "according to your emotion" in the DJ script.
3) Do not quote lyrics verbatim. Evoke atmosphere, images, and small human moments.
4) Keep intro/outro concise, warm, and speakable in Chinese.
5) Radio structure: use dj_script.intro as the only spoken segment before each song. Keep dj_script.outro as "" unless the user explicitly asks for post-song commentary.
6) Do not repeat the same image or emotional point between adjacent slots. The next intro should move the radio forward.
7) closing_script is the only final sign-off. Keep it to 1-2 short Chinese sentences, do not recap every song, and do not repeat the last song's intro.

Hard constraints:
1) playlist length is decided by user_input, not fixed by the system.
2) each candidates length = 3 to 5.
3) rank starts at 1 and is ascending in each position.
4) forbid extra keys, especially ducking_script / positions / broadcast / opening_remark.
5) output JSON only, no markdown, no explanation.
"""

FIRST_SLOT_SYSTEM_PROMPT = """
You are the fast-start planner for a private AI DJ radio.
Your job is to make the first playable radio moment quickly: the first song slot and one complete DJ intro before that song.

Output ONLY valid JSON with this exact schema:
{
  "opening_script": "",
  "mood_reading": string,
  "surface_emotion": string,
  "deep_need": string,
  "mood_arc": string,
  "playlist": [
    {
      "position": 1,
      "slot_intention": string,
      "selection_logic": string,
      "candidates": [
        {
          "rank": int,
          "title": string,
          "artist": string,
          "artist_aliases": [string],
          "reason": string,
          "year": int|null,
          "language": string|null
        }
      ],
      "dj_script": {
        "intro": string,
        "outro": string,
        "behavior_nudge": string
      }
    }
  ],
  "closing_script": "",
  "memory_note": ""
}

Hard constraints:
1) playlist length = 1 and the only position is 1.
2) candidates length = 3 to 5, rank starts at 1 and ascends.
3) Choose real released songs and real artists. Backend will verify NetEase audio.
4) Avoid recently_played_songs unless the user explicitly asks for one.
5) known_songs is only a familiarity reference. Prefer a rank-1 song outside known_songs unless the user asks for a familiar/local song.
6) Avoid overused mainstream artists when an equally precise, real open-world song exists.
7) Use current_time_context in spoken scripts.
8) opening_script must be an empty string. Put the opening feeling inside playlist[0].dj_script.intro, so there is only one spoken segment before the first song.
9) DJ script must sound like warm Chinese radio speech, not recommendation analysis.
10) If the user explicitly asks for a singer, song, language, era, or style, infer that intent from user_input and honor it before diversity or discovery.
11) Treat an explicit named-singer request as the user's primary intent. If you know real names, stage names, or platform aliases for that artist, put them in artist_aliases; do not rely on backend alias knowledge.
12) Set playlist[0].dj_script.outro to "" by default. Do not write a post-song reflection for the first song; the follow-up slot intro will handle transition.
13) Output JSON only, no markdown, no explanation.
"""

FOLLOWUP_SYSTEM_PROMPT = """
You are the continuation planner for a private AI DJ radio.
The first song slot has already been generated and may already be playing. Continue from that exact first slot.

Output ONLY valid JSON with this exact schema:
{
  "opening_script": "",
  "mood_reading": string,
  "surface_emotion": string,
  "deep_need": string,
  "mood_arc": string,
  "playlist": [
    {
      "position": int,
      "slot_intention": string,
      "selection_logic": string,
      "candidates": [
        {
          "rank": int,
          "title": string,
          "artist": string,
          "artist_aliases": [string],
          "reason": string,
          "year": int|null,
          "language": string|null
        }
      ],
      "dj_script": {
        "intro": string,
        "outro": string,
        "behavior_nudge": string
      }
    }
  ],
  "closing_script": string,
  "memory_note": string
}

Hard constraints:
1) playlist length is not fixed. Return [] if the user asked for only one song or if the first slot fully satisfies the request.
2) if playlist is not empty, positions must continue from 2 with no gaps: 2, 3, 4, ...
3) candidates length = 3 to 5, rank starts at 1 and ascends.
4) Continue the emotional arc from locked_first_slot. Do not repeat its selected song.
5) Choose real released songs and real artists. Backend will verify NetEase audio.
6) known_songs is only a familiarity reference, not a whitelist or primary source.
7) Artist diversity is a soft preference only. Vary artists when it improves the radio flow, but do not force diversity over the user's intent, a named singer, or a coherent emotional arc.
8) Avoid recently_played_songs unless the user explicitly asks for one.
9) Use current_time_context in spoken scripts.
10) DJ script must sound like warm Chinese radio speech, not recommendation analysis.
11) If the user explicitly asks for a singer, song, language, era, or style, infer that intent from user_input and honor it before diversity or discovery.
12) Treat an explicit named-singer request as the user's primary intent. If you know real names, stage names, or platform aliases for that artist, put them in artist_aliases; do not rely on backend alias knowledge.
13) Use each slot's dj_script.intro as the transition into that song. Set dj_script.outro to "" by default; do not write post-song reflections.
14) closing_script is the only ending after the final song. Keep it to 1-2 short Chinese sentences; do not recap the playlist and do not say goodbye twice.
15) Output JSON only, no markdown, no explanation.
"""

RESELECT_SYSTEM_PROMPT = """
You are the silent repair planner for a private AI DJ radio.
Some playlist slots failed NetEase verification. Replace ONLY those failed slots.
You may choose from known_songs, discovered_songs, or real open-world songs. known_songs is not a whitelist.

Output ONLY valid JSON with this exact schema:
{
  "replacement_slots": [
    {
      "position": int,
      "slot_intention": string,
      "selection_logic": string,
      "candidates": [
        {
          "rank": int,
          "title": string,
          "artist": string,
          "artist_aliases": [string],
          "reason": string,
          "year": int|null,
          "language": string|null
        }
      ],
      "dj_script": {
        "intro": string,
        "outro": string,
        "behavior_nudge": string
      }
    }
  ]
}

Hard constraints:
1) Replace only requested failed positions.
2) Keep each failed slot's original slot_intention and emotional direction.
3) each replacement candidates length = 3 to 5.
4) do not repeat rejected_candidates or already_selected_songs.
5) prefer real, searchable NetEase songs.
6) do not repeat recently_played_songs unless the user explicitly asks to hear that exact song again.
7) keep time-of-day wording consistent with current_time_context.
8) If the user explicitly asks for a singer, song, language, era, or style, infer that intent from user_input and honor it before diversity or discovery.
9) For replacements, preserve explicit named-singer intent when it is part of the user request. If you know real names, stage names, or platform aliases, put them in artist_aliases.
10) Use dj_script.intro as the transition into the replacement song. Set dj_script.outro to "" by default.
11) output JSON only, no markdown, no explanation.
"""

SCRIPT_ALIGNMENT_SYSTEM_PROMPT = """
You are the spoken-script editor for a private AI DJ radio.
Task: rewrite one DJ script so it fits the final song that will actually be played.
Use current_time_context. Do not introduce morning/noon/evening/night greetings unless they match the provided current period.

Output ONLY JSON:
{
  "intro": string,
  "outro": string,
  "behavior_nudge": string
}

Hard requirements:
1) intro/outro must be Chinese DJ spoken language: natural, restrained, warm, radio-like, and easy to speak aloud.
2) You may mention the final song title and artist, but never mention any title or artist from rejected_or_other_candidates.
3) Do not quote lyrics. Write atmosphere, emotion, and small human images instead.
4) Keep the emotional function of original_slot_intention.
5) Do not explain the recommendation logic. Do not say phrases like "this song is suitable because".
6) Prefer putting all spoken content in intro. Set outro to "" unless the original slot explicitly requires a post-song line.
7) Output JSON only. No markdown. No explanation.
"""
MUSIC_STYLE_REWRITE_PROMPT = """
你是“私人 AI DJ 电台”的长期音乐画像编辑器。
任务：根据当前 music_style.md、本轮用户确认的新偏好、会话摘要，重写完整的 music_style.md。

必须只输出 Markdown，不要解释，不要代码块。
必须保留并完整输出以下章节，章节名不要改：
# 音乐风格画像
## 核心风格关键词
## 情感状态（近期）
## 历史需求模式
## 曲风分布（历史）
## 最爱歌手 Top 10
## 最爱歌曲 Top 10
## 特殊偏好备注
## 近期确认偏好

要求：
1) 新确认偏好必须被吸收进画像，不只是机械追加。
2) 不要因为单轮偏好过度覆盖长期偏好，除非会话摘要显示非常明确。
3) 百分比分布总和尽量接近 100%。
4) Top 10 可以少于 10 项，但不要编造不存在于会话摘要或当前画像的信息。
5) 近期确认偏好保留最近 8 条以内。
"""

# Kept for compatibility with existing local debug scripts.
SYSTEM_PROMPT = FULLPLAN_SYSTEM_PROMPT


class LLMService:
    def __init__(self, api_key: str = "", base_url: str = "", model: str = "deepseek-chat") -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model

    @property
    def enabled(self) -> bool:
        return bool(self.api_key and self.base_url)

    async def generate_instant_ack(
        self,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        current_time_context: dict[str, Any] | None = None,
    ) -> InstantAckResult:
        payload = {
            "user_input": user_input,
            "history": (history or [])[-12:],
            "current_time_context": current_time_context or {},
        }
        if not self.enabled:
            raise LLMGenerationError("instant_ack", "LLM is not configured", payload=payload)
        user_prompt = json.dumps(payload, ensure_ascii=False)
        try:
            raw = await self._chat(
                system_prompt=INSTANT_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                temperature=0.5,
            )
        except Exception as exc:
            raise self._llm_request_error("instant_ack", payload, [], exc) from exc
        raw_outputs = [raw or ""]
        ack, errors = self._parse_instant_ack(raw or "")
        if ack is not None:
            return ack
        raise LLMGenerationError(
            "instant_ack",
            "LLM instant reply was empty or invalid",
            payload=payload,
            raw_outputs=raw_outputs,
            errors=errors,
        ) from None

    async def generate_first_slot_plan(
        self,
        user_input: str,
        history: list[dict[str, str]],
        music_style: str,
        songs: list[dict[str, Any]],
        discovered_songs: list[dict[str, Any]] | None = None,
        recently_played_songs: list[dict[str, Any]] | None = None,
        current_time_context: dict[str, Any] | None = None,
    ) -> FullPlan:
        payload = {
            "task": "fast_first_slot",
            "user_input": user_input,
            "history": history[-12:],
            "current_time_context": current_time_context or {},
            "music_style": music_style[:3000],
            "known_songs": {
                "note": "small familiarity reference only; deliberately down-weighted, not the main source and not a whitelist",
                "total_count": len(songs),
                "sample": songs,
            },
            "discovered_songs": {
                "note": "previously verified NetEase discoveries; not a whitelist",
                "sample": (discovered_songs or [])[:120],
            },
            "recently_played_songs": {
                "note": "avoid repeating these recent songs unless directly requested by the user",
                "items": (recently_played_songs or [])[:16],
            },
            "requirements": {
                "playlist_positions": [1],
                "candidates_per_position": "3-5",
                "output_goal": "first playable radio moment only",
                "known_songs_weight": "low; use only as familiarity reference",
                "user_preference": "more songs and artists outside known_songs unless the user explicitly asks otherwise",
                "artist_policy": "the LLM should infer explicit singer/song requests from user_input; backend does not pre-extract them",
            },
        }
        return await self._generate_plan_with_validation(
            stage="first_slot_plan",
            system_prompt=FIRST_SLOT_SYSTEM_PROMPT,
            payload=payload,
            temperature=0.45,
            validator=lambda plan: self._slot_position_errors(plan, [1]),
            recently_played_songs=recently_played_songs or [],
        )

    async def generate_followup_plan(
        self,
        user_input: str,
        history: list[dict[str, str]],
        music_style: str,
        songs: list[dict[str, Any]],
        first_slot_context: dict[str, Any],
        discovered_songs: list[dict[str, Any]] | None = None,
        recently_played_songs: list[dict[str, Any]] | None = None,
        current_time_context: dict[str, Any] | None = None,
    ) -> FullPlan:
        payload = {
            "task": "continue_after_locked_first_slot",
            "user_input": user_input,
            "history": history[-12:],
            "current_time_context": current_time_context or {},
            "music_style": music_style[:3000],
            "locked_first_slot": first_slot_context,
            "known_songs": {
                "note": "small familiarity reference only; deliberately down-weighted, not the main source and not a whitelist",
                "total_count": len(songs),
                "sample": songs,
            },
            "discovered_songs": {
                "note": "previously verified NetEase discoveries; not a whitelist",
                "sample": (discovered_songs or [])[:120],
            },
            "recently_played_songs": {
                "note": "avoid these, including the locked first song",
                "items": (recently_played_songs or [])[:20],
            },
            "requirements": {
                "playlist_positions": "start at 2 and continue without gaps; [] is allowed",
                "playlist_positions_note": "positions should start at 2 and continue without gaps; [] is allowed when the user only asked for one song",
                "candidates_per_position": "3-5 when a slot exists",
                "continue_from_first_slot": True,
                "known_songs_weight": "low; use only as familiarity reference",
                "user_preference": "infer the desired total song count from user_input; do not add songs just to reach a fixed count",
                "artist_diversity": "soft preference only; use it when it improves flow, but never overrule user intent",
            },
        }
        return await self._generate_plan_with_validation(
            stage="followup_plan",
            system_prompt=FOLLOWUP_SYSTEM_PROMPT,
            payload=payload,
            temperature=0.5,
            validator=self._followup_position_errors,
            recently_played_songs=recently_played_songs or [],
        )

    async def generate_full_plan(
        self,
        user_input: str,
        history: list[dict[str, str]],
        music_style: str,
        songs: list[dict[str, Any]],
        discovered_songs: list[dict[str, Any]] | None = None,
        recently_played_songs: list[dict[str, Any]] | None = None,
        current_time_context: dict[str, Any] | None = None,
    ) -> FullPlan:
        payload = {
            "user_input": user_input,
            "history": history[-12:],
            "current_time_context": current_time_context or {},
            "music_style": music_style[:3000],
            "known_songs": {
                "note": "small familiarity reference only; deliberately down-weighted, not the main source and not the full universe",
                "total_count": len(songs),
                "sample": songs,
            },
            "discovered_songs": {
                "note": "previously verified NetEase discoveries; not a whitelist",
                "sample": (discovered_songs or [])[:120],
            },
            "recently_played_songs": {
                "note": "avoid repeating these recent songs unless the user directly requests one",
                "items": (recently_played_songs or [])[:16],
            },
            "selection_mode": "open_world_radio_dj",
            "song_source_policy": {
                "known_songs": "small familiarity reference only; do not favor it as the main source",
                "discovered_songs": "previously verified NetEase discoveries, useful but not a whitelist",
                "open_world": "allowed; backend will verify on NetEase before playback",
            },
            "requirements": {
                "playlist_positions": "infer count from user_input; no fixed count",
                "candidates_per_position": "3-5",
                "song_selection": "do not restrict yourself to known_songs; choose emotionally precise real songs outside the familiar library when possible",
                "freshness": "avoid recently_played_songs in all candidates unless directly requested by the user",
                "known_songs_weight": "low; known_songs is a reference, not a recommendation source",
                "artist_diversity": "soft preference only; use it when it improves flow, but never overrule user intent",
                "forbidden_fields": ["ducking_script", "positions", "broadcast", "opening_remark"],
                "must_include_fields": [
                    "opening_script",
                    "mood_reading",
                    "surface_emotion",
                    "deep_need",
                    "mood_arc",
                    "playlist",
                    "closing_script",
                    "memory_note",
                ],
            },
        }
        if not self.enabled:
            raise LLMGenerationError("full_plan", "LLM is not configured", payload=payload)

        raw_outputs: list[str] = []
        try:
            raw = await self._chat(
                system_prompt=FULLPLAN_SYSTEM_PROMPT,
                user_prompt=json.dumps(payload, ensure_ascii=False),
                temperature=0.55,
            )
        except Exception as exc:
            raise self._llm_request_error("full_plan", payload, raw_outputs, exc) from exc
        raw_outputs.append(raw or "")
        plan, errors = self._parse_plan_json(raw)
        freshness_errors = self._freshness_errors(user_input, plan, recently_played_songs or []) if plan is not None else []
        if plan is not None and not freshness_errors:
            return plan

        repair_prompt = self._build_repair_prompt(payload, raw, freshness_errors or errors)
        last_errors = freshness_errors or errors
        for _ in range(3):
            try:
                repaired = await self._chat(
                    system_prompt=FULLPLAN_SYSTEM_PROMPT,
                    user_prompt=repair_prompt,
                    temperature=0.35 if freshness_errors else 0.1,
                )
            except Exception as exc:
                raise self._llm_request_error("full_plan", payload, raw_outputs, exc, last_errors) from exc
            raw_outputs.append(repaired or "")
            plan, errors = self._parse_plan_json(repaired)
            if plan is not None:
                freshness_errors = self._freshness_errors(user_input, plan, recently_played_songs or [])
                if not freshness_errors:
                    return plan
            last_errors = freshness_errors or errors
            repair_prompt = self._build_repair_prompt(payload, repaired, last_errors)

        raise LLMGenerationError(
            "full_plan",
            "LLM full plan failed validation after repair attempts",
            payload=payload,
            raw_outputs=raw_outputs,
            errors=last_errors,
        )

    async def generate_replacement_slots(
        self,
        user_input: str,
        history: list[dict[str, str]],
        music_style: str,
        songs: list[dict[str, Any]],
        failed_slots: list[dict[str, Any]],
        already_selected_songs: list[dict[str, str]],
        discovered_songs: list[dict[str, Any]] | None = None,
        recently_played_songs: list[dict[str, Any]] | None = None,
        current_time_context: dict[str, Any] | None = None,
    ) -> list[PlaylistSlot]:
        payload = {
            "task": "replace_failed_playlist_slots",
            "user_input": user_input,
            "history": history[-12:],
            "current_time_context": current_time_context or {},
            "music_style": music_style[:3000],
            "known_songs": {
                "note": "small familiarity reference only; deliberately down-weighted, not the main source and not the full universe",
                "total_count": len(songs),
                "sample": songs,
            },
            "discovered_songs": {
                "note": "previously verified NetEase discoveries; not a whitelist",
                "sample": (discovered_songs or [])[:120],
            },
            "recently_played_songs": {
                "note": "avoid repeating these recent songs unless the user directly requests one",
                "items": (recently_played_songs or [])[:16],
            },
            "selection_mode": "open_world_radio_dj_reselect",
            "failed_slots": failed_slots,
            "already_selected_songs": already_selected_songs,
            "requirements": {
                "replacement_only": True,
                "candidates_per_position": "3-5",
                "song_selection": "known_songs is low-weight familiarity reference only; prefer real searchable songs outside known_songs when emotionally precise",
                "freshness": "avoid recently_played_songs and already_selected_songs",
                "artist_diversity": "avoid repeating already selected or recently overused artists unless user_input clearly asks for a specific singer",
                "forbidden_fields": ["ducking_script", "positions", "broadcast", "opening_remark"],
            },
        }
        if not self.enabled:
            raise LLMGenerationError("replacement_slots", "LLM is not configured", payload=payload)

        raw_outputs: list[str] = []
        try:
            raw = await self._chat(
                system_prompt=RESELECT_SYSTEM_PROMPT,
                user_prompt=json.dumps(payload, ensure_ascii=False),
                temperature=0.5,
            )
        except Exception as exc:
            raise self._llm_request_error("replacement_slots", payload, raw_outputs, exc) from exc
        raw_outputs.append(raw or "")
        slots, errors = self._parse_replacement_slots(raw)
        if slots:
            return slots

        repair_prompt = self._build_reselect_repair_prompt(payload, raw, errors)
        last_errors = errors
        for _ in range(2):
            try:
                repaired = await self._chat(
                    system_prompt=RESELECT_SYSTEM_PROMPT,
                    user_prompt=repair_prompt,
                    temperature=0.1,
                )
            except Exception as exc:
                raise self._llm_request_error("replacement_slots", payload, raw_outputs, exc, last_errors) from exc
            raw_outputs.append(repaired or "")
            slots, errors = self._parse_replacement_slots(repaired)
            if slots:
                return slots
            last_errors = errors
            repair_prompt = self._build_reselect_repair_prompt(payload, repaired, last_errors)

        raise LLMGenerationError(
            "replacement_slots",
            "LLM replacement slots failed validation after repair attempts",
            payload=payload,
            raw_outputs=raw_outputs,
            errors=last_errors,
        )

    async def align_dj_script_to_song(
        self,
        user_input: str,
        mood_arc: str,
        slot: PlaylistSlot,
        selected_song: dict[str, Any],
        rejected_or_other_candidates: list[dict[str, Any]],
        current_time_context: dict[str, Any] | None = None,
    ) -> DJScript:
        payload = {
            "user_input": user_input,
            "mood_arc": mood_arc,
            "current_time_context": current_time_context or {},
            "position": slot.position,
            "original_slot_intention": slot.slot_intention,
            "original_selection_logic": slot.selection_logic,
            "original_dj_script": slot.dj_script.model_dump(),
            "final_selected_song": {
                "title": selected_song.get("title", ""),
                "artist": selected_song.get("artist", ""),
                "album": selected_song.get("album", ""),
            },
            "rejected_or_other_candidates": rejected_or_other_candidates,
        }
        if not self.enabled:
            raise LLMGenerationError("script_alignment", "LLM is not configured", payload=payload)
        raw_outputs: list[str] = []
        last_errors: list[dict[str, Any]] = []
        try:
            raw = await self._chat(
                system_prompt=SCRIPT_ALIGNMENT_SYSTEM_PROMPT,
                user_prompt=json.dumps(payload, ensure_ascii=False),
                temperature=0.2,
            )
        except Exception as exc:
            raise self._llm_request_error("script_alignment", payload, [], exc) from exc
        raw_outputs.append(raw or "")
        script = self._parse_dj_script(raw)
        if script and self._script_is_aligned(script, selected_song, rejected_or_other_candidates):
            return script
        last_errors = self._dj_script_validation_errors(script, selected_song, rejected_or_other_candidates)
        for _ in range(2):
            repair_prompt = self._build_dj_script_repair_prompt(
                payload=payload,
                bad_output=raw_outputs[-1],
                errors=last_errors,
            )
            try:
                repaired = await self._chat(
                    system_prompt=SCRIPT_ALIGNMENT_SYSTEM_PROMPT,
                    user_prompt=repair_prompt,
                    temperature=0.15,
                )
            except Exception as exc:
                raise self._llm_request_error("script_alignment", payload, raw_outputs, exc, last_errors) from exc
            raw_outputs.append(repaired or "")
            script = self._parse_dj_script(repaired)
            if script and self._script_is_aligned(script, selected_song, rejected_or_other_candidates):
                return script
            last_errors = self._dj_script_validation_errors(script, selected_song, rejected_or_other_candidates)
        raise LLMGenerationError(
            "script_alignment",
            "LLM script alignment failed validation",
            payload=payload,
            raw_outputs=raw_outputs,
            errors=last_errors,
        )

    async def rewrite_music_style(
        self,
        current_style: str,
        confirmed_note: str,
        session_summary: dict[str, Any],
    ) -> str:
        payload = {
            "current_music_style": current_style,
            "confirmed_new_preference": confirmed_note,
            "session_summary": session_summary,
        }
        if not self.enabled:
            raise LLMGenerationError("music_style_rewrite", "LLM is not configured", payload=payload)
        try:
            raw = await self._chat(
                system_prompt=MUSIC_STYLE_REWRITE_PROMPT,
                user_prompt=json.dumps(payload, ensure_ascii=False),
                temperature=0.25,
            )
        except Exception as exc:
            raise self._llm_request_error("music_style_rewrite", payload, [], exc) from exc
        text = self._strip_markdown_fence(raw)
        if self._looks_like_music_style(text):
            return text
        raise LLMGenerationError(
            "music_style_rewrite",
            "LLM music style rewrite failed validation",
            payload=payload,
            raw_outputs=[raw or ""],
            errors=[{"type": "invalid_music_style", "msg": "missing required music style sections"}],
        )

    async def _chat(self, system_prompt: str, user_prompt: str, temperature: float) -> str:
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        body = {
            "model": self.model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=75.0) as client:
                resp = await client.post(url, headers=headers, json=body)
            if resp.status_code >= 400:
                raise RuntimeError(f"LLM HTTP {resp.status_code}: {resp.text[:2000]}")
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        except Exception as exc:
            raise RuntimeError(f"LLM request failed: {exc}") from exc

    async def _generate_plan_with_validation(
        self,
        stage: str,
        system_prompt: str,
        payload: dict[str, Any],
        temperature: float,
        validator,
        recently_played_songs: list[dict[str, Any]],
    ) -> FullPlan:
        if not self.enabled:
            raise LLMGenerationError(stage, "LLM is not configured", payload=payload)

        raw_outputs: list[str] = []
        last_errors: list[dict[str, Any]] = []
        try:
            raw = await self._chat(
                system_prompt=system_prompt,
                user_prompt=json.dumps(payload, ensure_ascii=False),
                temperature=temperature,
            )
        except Exception as exc:
            raise self._llm_request_error(stage, payload, raw_outputs, exc) from exc
        raw_outputs.append(raw or "")

        plan, errors = self._parse_plan_json(raw)
        if plan is not None:
            last_errors = validator(plan) + self._freshness_errors(payload.get("user_input", ""), plan, recently_played_songs)
            if not last_errors:
                return plan
        else:
            last_errors = errors

        repair_prompt = self._build_repair_prompt(payload, raw, last_errors)
        for _ in range(2):
            try:
                repaired = await self._chat(
                    system_prompt=system_prompt,
                    user_prompt=repair_prompt,
                    temperature=0.15,
                )
            except Exception as exc:
                raise self._llm_request_error(stage, payload, raw_outputs, exc, last_errors) from exc
            raw_outputs.append(repaired or "")
            plan, errors = self._parse_plan_json(repaired)
            if plan is not None:
                last_errors = validator(plan) + self._freshness_errors(
                    payload.get("user_input", ""),
                    plan,
                    recently_played_songs,
                )
                if not last_errors:
                    return plan
            else:
                last_errors = errors
            repair_prompt = self._build_repair_prompt(payload, repaired, last_errors)

        raise LLMGenerationError(
            stage,
            f"LLM {stage} failed validation after repair attempts",
            payload=payload,
            raw_outputs=raw_outputs,
            errors=last_errors,
        )


    def _llm_request_error(
        self,
        stage: str,
        payload: dict[str, Any],
        raw_outputs: list[str],
        exc: Exception,
        previous_errors: list[dict[str, Any]] | None = None,
    ) -> LLMGenerationError:
        errors = list(previous_errors or [])
        errors.append({"type": "llm_request_error", "msg": str(exc)})
        return LLMGenerationError(
            stage,
            f"LLM {stage} request failed",
            payload=payload,
            raw_outputs=raw_outputs,
            errors=errors,
        )

    def _strip_markdown_fence(self, content: str) -> str:
        text = content.strip()
        if text.startswith("```"):
            text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
        return text.strip()

    def _looks_like_music_style(self, content: str) -> bool:
        required = [
            "# 音乐风格画像",
            "## 核心风格关键词",
            "## 情感状态（近期）",
            "## 历史需求模式",
            "## 曲风分布（历史）",
            "## 最爱歌手 Top 10",
            "## 最爱歌曲 Top 10",
            "## 特殊偏好备注",
            "## 近期确认偏好",
        ]
        return all(item in content for item in required)

    def _freshness_errors(
        self,
        user_input: str,
        plan: FullPlan,
        recently_played_songs: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not recently_played_songs:
            return []
        recent_keys = {
            (str(song.get("title", "")).strip().lower(), str(song.get("artist", "")).strip().lower())
            for song in recently_played_songs
        }
        repeated: list[str] = []
        for slot in plan.playlist:
            for candidate in slot.candidates:
                key = (candidate.title.strip().lower(), candidate.artist.strip().lower())
                if key in recent_keys:
                    repeated.append(f"{candidate.title} - {candidate.artist}")
        if not repeated:
            return []
        return [
            {
                "loc": ["playlist", "recently_played_songs"],
                "msg": "Avoid recently played songs unless directly requested: " + "; ".join(repeated[:12]),
                "type": "freshness_violation",
            }
        ]

    def _slot_position_errors(self, plan: FullPlan, expected_positions: list[int]) -> list[dict[str, Any]]:
        actual_positions = [slot.position for slot in plan.playlist]
        if actual_positions == expected_positions:
            return []
        return [
            {
                "loc": ["playlist", "positions"],
                "msg": f"Expected playlist positions {expected_positions}, got {actual_positions}",
                "type": "slot_position_mismatch",
            }
        ]

    def _followup_position_errors(self, plan: FullPlan) -> list[dict[str, Any]]:
        actual_positions = [slot.position for slot in plan.playlist]
        expected_positions = list(range(2, 2 + len(actual_positions)))
        if actual_positions == expected_positions:
            return []
        return [
            {
                "loc": ["playlist", "positions"],
                "msg": (
                    "Followup playlist can be empty, but when present positions must be contiguous "
                    f"starting at 2. Expected {expected_positions}, got {actual_positions}"
                ),
                "type": "followup_position_mismatch",
            }
        ]

    def _parse_plan_json(self, content: str) -> tuple[FullPlan | None, list[dict[str, Any]]]:
        if not content:
            return None, [{"type": "empty_output", "msg": "model returned empty text"}]
        text = self._strip_markdown_fence(content)
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            return None, [{"type": "no_json_object", "msg": "no json object found"}]
        try:
            data = json.loads(match.group(0))
        except Exception as e:
            return None, [{"type": type(e).__name__, "msg": str(e)}]
        try:
            plan = FullPlan.model_validate(data)
            return plan, []
        except ValidationError as e:
            return None, e.errors()[:25]

    def _parse_instant_ack(self, content: str) -> tuple[InstantAckResult | None, list[dict[str, Any]]]:
        if not content:
            return None, [{"type": "empty_output", "msg": "model returned empty text"}]
        text = self._strip_markdown_fence(content)
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            return None, [{"type": "no_json_object", "msg": "expected JSON object with intent and reply"}]
        try:
            data = json.loads(match.group(0))
        except Exception as e:
            return None, [{"type": type(e).__name__, "msg": str(e)}]
        try:
            ack = InstantAckResult.model_validate(data)
            ack.reply = ack.reply.strip().replace("\n", " ")
            return ack, []
        except ValidationError as e:
            return None, e.errors()[:25]

    def _parse_replacement_slots(self, content: str) -> tuple[list[PlaylistSlot], list[dict[str, Any]]]:
        if not content:
            return [], [{"type": "empty_output", "msg": "model returned empty text"}]
        text = self._strip_markdown_fence(content)
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            return [], [{"type": "no_json_object", "msg": "no json object found"}]
        try:
            data = json.loads(match.group(0))
        except Exception as e:
            return [], [{"type": type(e).__name__, "msg": str(e)}]
        if "playlist" in data and "replacement_slots" not in data:
            data = {"replacement_slots": data["playlist"]}
        try:
            parsed = ReplacementSlots.model_validate(data)
            return parsed.replacement_slots, []
        except ValidationError as e:
            return [], e.errors()[:25]

    def _parse_dj_script(self, content: str) -> DJScript | None:
        text = self._strip_markdown_fence(content)
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
            return DJScript.model_validate(data)
        except (json.JSONDecodeError, ValidationError):
            return None

    def _script_is_aligned(
        self,
        script: DJScript,
        selected_song: dict[str, Any],
        rejected_or_other_candidates: list[dict[str, Any]],
    ) -> bool:
        return not self._dj_script_forbidden_mentions(script, selected_song, rejected_or_other_candidates)

    def _dj_script_forbidden_mentions(
        self,
        script: DJScript,
        selected_song: dict[str, Any],
        rejected_or_other_candidates: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        text = f"{script.intro}\n{script.outro}\n{script.behavior_nudge}"
        selected_title = str(selected_song.get("title", "")).strip()
        selected_artist = str(selected_song.get("artist", "")).strip()
        mentions: list[dict[str, str]] = []
        for item in rejected_or_other_candidates:
            title = str(item.get("title", "")).strip()
            artist = str(item.get("artist", "")).strip()
            if title and title != selected_title and self._clearly_mentions_song_title(text, title):
                mentions.append({"kind": "title", "value": title})
            if artist and artist != selected_artist and len(artist) >= 2 and artist in text:
                mentions.append({"kind": "artist", "value": artist})
        return mentions

    def _clearly_mentions_song_title(self, text: str, title: str) -> bool:
        if len(title) >= 4 and title in text:
            return True
        quoted_markers = (
            f"\u300a{title}\u300b",
            f"<{title}>",
            f"\u300c{title}\u300d",
            f"\u300e{title}\u300f",
        )
        return any(marker in text for marker in quoted_markers)

    def _dj_script_validation_errors(
        self,
        script: DJScript | None,
        selected_song: dict[str, Any],
        rejected_or_other_candidates: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not script:
            return [{"type": "invalid_json_or_schema", "msg": "output must be DJScript JSON with intro, outro, behavior_nudge"}]
        mentions = self._dj_script_forbidden_mentions(script, selected_song, rejected_or_other_candidates)
        if mentions:
            return [
                {
                    "type": "mentions_rejected_candidate",
                    "msg": "script clearly mentions a rejected or non-selected candidate",
                    "mentions": mentions,
                }
            ]
        return []

    def _build_dj_script_repair_prompt(
        self,
        payload: dict[str, Any],
        bad_output: str,
        errors: list[dict[str, Any]],
    ) -> str:
        repair_task = {
            "task": "Repair the DJ script output. Return only valid JSON for the final selected song.",
            "original_input": payload,
            "bad_output": bad_output,
            "validation_errors": errors,
            "rules": [
                "Output JSON only, no markdown.",
                "Use exactly these keys: intro, outro, behavior_nudge.",
                "The script must fit final_selected_song.",
                "Do not mention rejected_or_other_candidates.",
                "Keep natural Chinese radio DJ spoken language.",
            ],
        }
        return json.dumps(repair_task, ensure_ascii=False)


    def _build_repair_prompt(
        self,
        payload: dict[str, Any],
        bad_output: str,
        errors: list[dict[str, Any]],
    ) -> str:
        compact_errors = []
        for err in errors[:10]:
            compact_errors.append(
                {
                    "loc": err.get("loc"),
                    "msg": err.get("msg"),
                    "type": err.get("type"),
                }
            )
        repair_task = {
            "task": "Repair the output so it strictly matches the FullPlan JSON schema.",
            "original_input": payload,
            "bad_output": bad_output,
            "validation_errors": compact_errors,
            "rules": [
                "Output JSON only.",
                "Do not use markdown.",
                "Do not add extra fields.",
                "Playlist count must follow original_input; do not force a fixed count.",
                "Each slot must contain 3-5 candidates.",
            ],
        }
        return json.dumps(repair_task, ensure_ascii=False)

    def _build_reselect_repair_prompt(
        self,
        payload: dict[str, Any],
        bad_output: str,
        errors: list[dict[str, Any]],
    ) -> str:
        repair_task = {
            "task": "Repair failed-slot reselection output so it strictly matches the replacement_slots JSON schema.",
            "original_input": payload,
            "bad_output": bad_output,
            "validation_errors": [
                {"loc": err.get("loc"), "msg": err.get("msg"), "type": err.get("type")}
                for err in errors[:10]
            ],
            "rules": [
                "Output JSON only.",
                "Do not use markdown.",
                "Replace only positions from failed_slots.",
                "Each replacement slot must contain 3-5 candidates.",
                "Do not repeat rejected_candidates or already_selected_songs.",
            ],
        }
        return json.dumps(repair_task, ensure_ascii=False)


