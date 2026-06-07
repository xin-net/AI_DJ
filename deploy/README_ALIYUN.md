# Deployment Guide

This project can be deployed as two containers:

- `ai-dj-app`: FastAPI backend plus static frontend.
- `netease-api`: local NetEase Cloud Music API service, used only by `ai-dj-app` inside Docker Compose.

Recommended production shape:

```text
Browser -> Nginx :80/:443 -> 127.0.0.1:8000 -> ai-dj-app -> netease-api:3000
```

Do not expose `8000` or `3000` directly to the public internet unless you understand the risk.

## 1. Build Images

Main app:

```bash
docker build -t ai-dj-app:latest .
```

NetEase API service:

```bash
docker build -t ai-dj-netease-api:latest ./third_party/netease_api_service
```

If you use a private registry, tag and push the images yourself:

```bash
docker tag ai-dj-app:latest your-registry.example.com/namespace/ai-dj-app:latest
docker push your-registry.example.com/namespace/ai-dj-app:latest

docker tag ai-dj-netease-api:latest your-registry.example.com/namespace/ai-dj-netease-api:latest
docker push your-registry.example.com/namespace/ai-dj-netease-api:latest
```

## 2. Prepare Server Directory

```bash
mkdir -p /opt/ai_dj/backend /opt/ai_dj/data
cd /opt/ai_dj
```

Upload these files:

```text
docker-compose.yml
backend/.env
data/songs.json
data/music_style.md
```

Optional runtime files if you want to preserve local state:

```text
backend/app.db
data/netease_music_links.json
data/cache/
```

For a fresh deployment, create empty/runtime files from examples:

```bash
cp backend/.env.example backend/.env
cp data/songs.example.json data/songs.json
cp data/music_style.example.md data/music_style.md
touch backend/app.db
```

Then edit `backend/.env` with real secrets on the server. Do not commit that file.

## 3. Configure Compose Image Names

Copy the example:

```bash
cp deploy/compose.env.example .env
```

Edit `.env` if you use registry images:

```text
AI_DJ_APP_IMAGE=your-registry.example.com/namespace/ai-dj-app:latest
NETEASE_API_IMAGE=your-registry.example.com/namespace/ai-dj-netease-api:latest
```

If you build locally on the server, the default local image names in `docker-compose.yml` are enough.

## 4. Start Containers

```bash
docker compose pull || true
docker compose up -d --build
docker compose ps
```

Logs:

```bash
docker compose logs -f ai-dj-app
docker compose logs -f netease-api
```

Health check:

```bash
curl -I http://127.0.0.1:8000/
```

## 5. Nginx Reverse Proxy

Install Nginx and copy the example config:

```bash
cp deploy/aliyun-nginx.conf /etc/nginx/conf.d/ai-dj.conf
nginx -t
systemctl reload nginx
```

Edit `server_name` before production use.

## 6. Data Persistence

The compose file mounts:

```yaml
volumes:
  - ./backend/app.db:/app/backend/app.db
  - ./data:/app/data
```

So image updates will not erase conversation history, music profile, or playback cache as long as those host files/directories are preserved.

## 7. Backup

Back up these runtime files regularly:

```text
/opt/ai_dj/backend/app.db
/opt/ai_dj/backend/.env
/opt/ai_dj/data/music_style.md
/opt/ai_dj/data/netease_music_links.json
/opt/ai_dj/data/cache/
```