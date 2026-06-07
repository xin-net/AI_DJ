# CODEX_START_HERE

This file is a developer handoff for Moodwave AI Radio.

The product-design document in `docs/` may provide additional context, but this file describes the current code behavior and development boundaries.

## Product Principle

This is not a tag-matching music recommender.

It is an AI DJ radio experience:

- The user speaks in natural language.
- The DJ responds conversationally.
- If the user wants music, the LLM plans songs and DJ scripts.
- Code validates structure and playback, but does not replace the LLM's semantic or musical judgment.

Core rule:

```text
LLM owns user-semantics, song taste, and DJ expression.
Backend owns validation, playback verification, caching, TTS, history, and frontend orchestration.
```

Avoid backend hard rules such as artist-name extraction, alias matching, or keyword-based user-intent decisions.

## Current Request Flow

### 1. User Message

Frontend calls:

```text
POST /api/dj/message
```

Backend entry:

```text
backend/app/services/dj_orchestrator.py
DJOrchestrator.start_message()
```

### 2. Instant Ack and Intent Routing

LLM call:

```text
LLMService.generate_instant_ack()
```

Expected JSON:

```json
{
  "intent": "chat_only | radio_request | ambiguous",
  "reply": "one DJ-style Chinese sentence"
}
```

Intent behavior:

- `chat_only`: reply only; do not start music planning.
- `ambiguous`: reply and gently ask whether to arrange music; do not start planning.
- `radio_request`: start first-song planning.

Do not add backend keyword rules for this. Trust the LLM's structured intent output.

### 3. First Slot Planning

LLM call:

```text
LLMService.generate_first_slot_plan()
```

Goal:

- Return only `position = 1`.
- Return candidates for the first song.
- Put the first spoken DJ segment in `playlist[0].dj_script.intro`.
- Keep `opening_script` empty to avoid duplicate pre-song speech.

### 4. Follow-Up Planning

LLM call:

```text
LLMService.generate_followup_plan()
```

The first slot may already be playing. The follow-up prompt receives the locked first slot as context.

Rules:

- If the user asked for only one song, return an empty playlist.
- Otherwise positions continue from 2 with no gaps.
- `dj_script.outro` should usually be empty; transitions are handled by the next slot intro.

### 5. Playback Verification

Provider:

```text
backend/app/providers/netease_music.py
```

Current music provider is NetEase Cloud Music only.

The provider:

- Searches/normalizes songs.
- Gets real audio URLs when possible.
- Caches playable links in `data/netease_music_links.json`.
- Reports playback modes to the frontend.

QQ Music was removed.

## Song Selection Rules

`data/songs.json` is a familiarity reference only.

It is not a whitelist.

The LLM may recommend real songs outside `songs.json`. If the user explicitly asks for a singer, song, language, era, or style, the LLM should infer and satisfy that intent.

Recent dedupe is a soft constraint:

```text
Avoid recently_played_songs unless the user explicitly asks to hear them again.
```

## DJ Script Rules

The current playback model is serial:

```text
DJ speech -> song -> DJ speech -> song -> closing
```

Do not implement these unless explicitly requested again:

- speech-over-music
- ducking
- crossfade
- beat matching
- waveform analysis
- dual-track mixing

Writing style:

- Sound like a human radio DJ.
- Do not sound like a recommendation explanation.
- Do not quote lyrics verbatim.
- Do not repeat the same image or emotional point between adjacent slots.
- Use `closing_script` as the only final sign-off.

## Removed / Not Implemented

### Speech-to-Text Input

Removed.

Reason: browser microphone access on public HTTP/IP is unreliable without HTTPS and a domain.

The codebase should not contain:

```text
/api/stt/transcribe
STTService
AZURE_STT_*
voiceBtn
```

### QQ Music

Removed. Use NetEase only.

### Local Music Library

Do not scan local mp3/flac files.

### Ducking / Pressed-Song DJ Speech

Not implemented. Keep serial speech/song playback.

## Runtime Data Policy

Do not commit runtime/private files:

```text
backend/.env
backend/.env.local
backend/app.db
data/songs.json
data/music_style.md
data/netease_music_links.json
data/cache/
data/debug/
```

Commit example files instead:

```text
backend/.env.example
data/songs.example.json
data/music_style.example.md
```

## Local Setup

```powershell
Copy-Item backend/.env.example backend/.env
Copy-Item data/songs.example.json data/songs.json
Copy-Item data/music_style.example.md data/music_style.md
New-Item -ItemType File -Force backend/app.db | Out-Null
```

Start NetEase API:

```powershell
cd third_party/netease_api_service
npm install
npm start
```

Start main app:

```powershell
cd d:\ai_dj
python -m pip install -r backend/requirements.txt
$env:PYTHONPATH='backend'
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

## Deployment

Deployment guide:

```text
deploy/README_ALIYUN.md
```

Image names should be provided by deployment environment variables, not hard-coded to a private registry in public docs.

## Verification

Frontend:

```powershell
node --check backend/static/app.js
```

Backend:

```powershell
python -m compileall backend/app
$env:PYTHONPATH='backend'; python -c "from app.main import app; print(app.title)"
```

After compile checks, remove generated caches before committing if desired:

```powershell
Get-ChildItem backend -Recurse -Force -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
```