# Moodwave AI Radio

Moodwave AI Radio is a private AI DJ radio prototype. Users chat with the DJ in natural language, describe a mood/story/context, and the system responds like a radio host, plans songs, generates DJ scripts, validates playable NetEase Cloud Music audio, and plays the segment in a chat-style interface.

## Current Features

- Chat-style web UI with session history.
- LLM instant acknowledgement with intent routing:
  - `chat_only`: reply only, no music planning.
  - `ambiguous`: reply and gently ask whether to arrange music.
  - `radio_request`: continue to music planning.
- Fast first-slot planning: generate the first playable song and intro first.
- Background follow-up planning while the first song is playing.
- Open-world song recommendation: `data/songs.json` is a familiarity reference, not a whitelist.
- NetEase Cloud Music playback through a local API service and cached playable URLs.
- Azure Neural TTS for DJ speech, with browser Web Speech fallback.
- Playback lifecycle logging: song start/end/error, buffer wait, interruption, and speech playback events.
- User-confirmed music profile updates in `data/music_style.md`.
- Docker Compose deployment support.

## Not Included

- Speech-to-text voice input. It was removed because browser microphone access on public IP over HTTP is unreliable without HTTPS.
- QQ Music playback. The project currently uses NetEase Cloud Music only.
- Ducking, crossfade, beat-matched DJ mixing, or speech-over-music.
- Local mp3/flac library scanning.

## Repository Safety

This repository should not contain secrets or personal runtime data.

Ignored local files include:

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

Public example files are included instead:

```text
backend/.env.example
data/songs.example.json
data/music_style.example.md
```

## Directory Layout

```text
backend/                         FastAPI backend and static frontend
  app/                           Backend application code
  static/                        HTML/CSS/JS frontend
  tools/                         Local debug tools
  requirements.txt               Python dependencies
  .env.example                   Public environment template

data/
  songs.example.json             Public sample familiar-song reference
  music_style.example.md         Public sample user profile

docs/
  CODEX_START_HERE.md            Developer handoff notes
  Private product docx           Optional product-design document

deploy/                          Generic deployment docs and Nginx example
third_party/netease_api_service/ Local NetEase API container service
Dockerfile                       Main app image
docker-compose.yml               Local/server compose file
```

## First-Time Local Setup

From the project root:

```powershell
Copy-Item backend/.env.example backend/.env
Copy-Item data/songs.example.json data/songs.json
Copy-Item data/music_style.example.md data/music_style.md
New-Item -ItemType File -Force backend/app.db | Out-Null
```

Then edit `backend/.env` and fill your own API keys/cookies.

## Start NetEase API Service Locally

```powershell
cd third_party/netease_api_service
npm install
npm start
```

The app expects the local NetEase API at:

```text
http://127.0.0.1:3000
```

## Start Main App Locally

```powershell
cd d:\ai_dj
python -m pip install -r backend/requirements.txt
$env:PYTHONPATH='backend'
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Open:

```text
http://127.0.0.1:8000/
```

## Docker Compose

```powershell
docker compose up -d --build
docker compose ps
```

The main service binds to:

```text
127.0.0.1:8000
```

For public deployment, place Nginx in front of it.

## Environment Variables

See `backend/.env.example`.

Important variables:

```text
DEEPSEEK_API_KEY
DEEPSEEK_BASE_URL
DEEPSEEK_MODEL

AZURE_SPEECH_KEY
AZURE_SPEECH_REGION
AZURE_TTS_VOICE
AZURE_TTS_STYLE
AZURE_TTS_STYLE_DEGREE
AZURE_TTS_RATE
AZURE_TTS_PITCH
AZURE_TTS_SENTENCE_SILENCE_MS
AZURE_TTS_OUTPUT_FORMAT
AZURE_TTS_PREPROCESS

NETEASE_MUSIC_ENABLED
NETEASE_MUSIC_API_BASE
NETEASE_MUSIC_AUDIO_ENABLED
NETEASE_MUSIC_AUDIO_API_BASE
NETEASE_MUSIC_COOKIE
NETEASE_MUSIC_AUDIO_LEVEL
NETEASE_MUSIC_PROBE_AUDIO

RECENT_DEDUPE_SESSION_LIMIT
RECENT_DEDUPE_SONG_LIMIT
```

## API Overview

```text
POST /api/dj/message
GET  /api/dj/session/{session_id}/stream
GET  /api/dj/session/{session_id}
POST /api/dj/session/{session_id}/interrupt
POST /api/dj/session/{session_id}/playback-event
POST /api/dj/session/{session_id}/finish
GET  /api/history
GET  /api/history/{session_id}
GET  /api/me
GET  /api/music-style
POST /api/music-style/update-confirmed
GET  /api/tts/presets
POST /api/tts/preview
```

## Deployment

See:

```text
deploy/README_ALIYUN.md
```

Image names are configurable through deployment `.env`:

```text
AI_DJ_APP_IMAGE=your-registry.example.com/namespace/ai-dj-app:latest
NETEASE_API_IMAGE=your-registry.example.com/namespace/ai-dj-netease-api:latest
```

## Verification

Frontend syntax check:

```powershell
node --check backend/static/app.js
```

Backend import/compile check:

```powershell
python -m compileall backend/app
$env:PYTHONPATH='backend'; python -c "from app.main import app; print(app.title)"
```

Remove generated Python caches before committing if desired:

```powershell
Get-ChildItem backend -Recurse -Force -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
```