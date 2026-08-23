# ⚡ BeatSync Studio Pro

An automated beat-synced video editing engine and web studio. It detects onset
rhythm hits in a music track (`librosa`), slices B-roll clips exactly on the
beats, and renders the montage with real transitions, aspect-ratio formatting,
and color grading — powered by a native **ffmpeg filter-graph engine** with a
MoviePy fallback. Media lives in **MinIO S3 object storage**, task tracking in
**PostgreSQL**.

---

## ✨ Features

- **Beat & onset detection** — librosa onset-strength peaks + beat tracking,
  with per-onset strength scores and musical slicing modes: onset sync,
  every beat, every bar, and "on drops" (strongest hits only).
- **Interactive waveform editor** — drag, add, and delete cut markers directly
  on the waveform; markers snap to detected onsets; click to audition.
- **Exact beat-aligned transitions** — transitions are centered on beat
  boundaries via a shared segment planner, so cuts never drift off the grid.
- **ffmpeg xfade render engine** — crossfades, fades, wipes, slides, and more
  encoded in a single ffmpeg pass (with automatic MoviePy fallback).
- **Beat-matched effects & speed ramps** — flash, zoom-punch, and shake pulses
  fired exactly on the beat hits, plus 2x speed ramps into cuts.
- **Smart clip selection** — a fast ffmpeg scene/black-frame scan steers
  segment picks inside shots and away from black frames (cached per clip).
- **Per-cut clip control & seeded shuffle** — pin any clip to any cut; renders
  are reproducible via a shuffle seed.
- **Quick preview & quality presets** — 480p instant previews, then 720p,
  1080p, or 4K finals.
- **Aspect ratios** — 16:9, 9:16 vertical (TikTok/Reels/Shorts), 1:1 square.
- **Color grading** — cinematic, cyberpunk, vintage sepia, vibrant, monochrome.
- **Distributed render queue** — RQ workers on Redis (scale with
  `--scale beatsync-worker=N`), automatic retries, cancellation, live progress
  over Server-Sent Events, and stale/stuck task reaping. Falls back to a
  bounded local worker-process pool when Redis is absent.
- **Accounts & projects** — optional sign-in (scrypt + signed session cookies)
  scoping media, renders, and saved projects per user; the full editor state
  can be saved and reloaded as named projects.
- **Render history** — recent renders listed in the studio with replay and
  download.
- **MinIO + PostgreSQL + Alembic** — object storage for media (with presigned
  playback URLs), full task/metadata persistence, and versioned schema
  migrations (`python -m app.migrate`, run automatically in Docker); the app
  degrades gracefully to local disk when MinIO is unavailable.

---

## 🛠️ Service Architecture & Ports

| Service | Internal Port | Host Port | Purpose |
| :--- | :--- | :--- | :--- |
| **BeatSync Web Studio** | `8000` | `8000` | Web UI & FastAPI backend API |
| **MinIO S3 API** | `9000` | `9005` | S3 Object Storage API |
| **MinIO Console** | `9001` | `9006` | MinIO browser dashboard |
| **PostgreSQL DB** | `5432` | `5433` | PostgreSQL database (`beatsync_db`) |

Key environment variables (see `docker-compose.yml`):

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `RENDER_ENGINE` | `auto` | `auto` / `ffmpeg` / `moviepy` |
| `REDIS_URL` | unset | Enables the distributed RQ render queue |
| `MAX_CONCURRENT_RENDERS` | `2` | Local worker pool size (no-Redis mode) |
| `RENDER_RETRIES` | `1` | Automatic retries per failed render |
| `MAX_UPLOAD_MB` | `500` | Upload size cap |
| `RETENTION_HOURS` | `24` | Local media cache retention |
| `MINIO_PUBLIC_ENDPOINT` | `localhost:9005` | Browser-reachable MinIO host for presigned URLs |
| `SECRET_KEY` | random | Session-cookie signing key (set in production) |

Credentials can be overridden with a `.env` file next to `docker-compose.yml`
(`POSTGRES_PASSWORD`, `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`, `SECRET_KEY`).
Scale render throughput with `docker compose up -d --scale beatsync-worker=4`.

---

## 🚀 Quick Start with Docker Compose

1. **Clone the repository**:
   ```bash
   git clone https://github.com/Leul120/video-gen.git
   cd video-gen
   ```

2. **Start the stack**:
   ```bash
   docker compose up -d
   ```

3. **Open the studio** at **`http://localhost:8000`**

---

## 🧪 Local Testing & Standalone Run

Run without Docker (PostgreSQL/MinIO optional — falls back to local disk, and
SQLite if you set `DATABASE_URL=sqlite:///./beatsync.db`):

```bash
./run.sh
```

Run the test suite:

```bash
PYTHONPATH=. ./venv/bin/pytest tests/
```

---

## 📄 License

MIT License.
