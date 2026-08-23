# ⚡ BeatSync Studio Pro

An automated CapCut-style video editing engine and web studio that automatically extracts audio from videos, detects onset musical rhythm spikes (`librosa`), slices and cuts B-roll video clips on beat hits, applies dynamic multi-transitions, aspect ratio formatting, color grading filters, and stores all assets in **MinIO S3 Object Storage** with task tracking in **PostgreSQL**.

---

## ✨ Features

- 🎵 **Automatic Video-to-Audio Extraction**: Drop any video file into the audio slot to extract its soundtrack automatically via FFmpeg/MoviePy.
- ⚡ **True Onset & Beat Rhythm Detection**: Uses `librosa` onset strength peak detection to find real drum hits, bass drops, and musical transients.
- 🔀 **Dynamic Multi-Transition Engine**: Dynamically mixes transitions (Crossfade, Fade to Black, Flash Fade to White, Zoom) across cuts.
- 📱 **Multi-Aspect Ratio Formatting**: Supports 9:16 Vertical (TikTok/Reels/Shorts), 16:9 Widescreen (YouTube), and 1:1 Square (Instagram).
- 🎬 **Color Grading & Style Filters**: Cinematic Warmth, Cyberpunk Teal/Magenta, Sepia Vintage, Vibrant Boost, and Black & White Monochrome.
- 🗄️ **MinIO S3 Object Storage**: Media files stored in isolated S3 buckets (`audio-uploads`, `video-uploads`, `rendered-videos`).
- 🐘 **PostgreSQL Metadata & Task Persistence**: Full tracking of project records, media metadata, and real-time render progress logs.
- 🐳 **Docker Compose Orchestration**: Single-command launch for Python backend, MinIO S3 server, and PostgreSQL database.

---

## 🛠️ Service Architecture & Ports

| Service | Internal Port | Host Port | Purpose |
| :--- | :--- | :--- | :--- |
| **BeatSync Web Studio** | `8000` | `8000` | Web UI & FastAPI backend API |
| **MinIO S3 API** | `9000` | `9005` | S3 Object Storage API |
| **MinIO Console** | `9001` | `9006` | MinIO Browser Dashboard (`minioadmin` / `minioadminpassword`) |
| **PostgreSQL DB** | `5432` | `5433` | PostgreSQL database (`beatsync_db`) |

---

## 🚀 Quick Start with Docker Compose

1. **Clone the Repository**:
   ```bash
   git clone https://github.com/Leul120/video-gen.git
   cd video-gen
   ```

2. **Start the Docker Stack**:
   ```bash
   docker compose up -d
   ```

3. **Access the Web Studio**:
   Open your browser at **`http://localhost:8000`**

---

## 🧪 Local Testing & Standalone Run

To run without Docker:
```bash
./run.sh
```

To run unit tests:
```bash
PYTHONPATH=. ./venv/bin/pytest tests/
```

---

## 📄 License
MIT License.
