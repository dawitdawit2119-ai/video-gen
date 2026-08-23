#!/usr/bin/env bash
set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$SCRIPT_DIR"

if [ ! -d "venv" ]; then
    echo "Creating python virtual environment..."
    python3 -m venv venv
    ./venv/bin/pip install moviepy librosa soundfile imageio-ffmpeg numpy fastapi uvicorn python-multipart
fi

echo "Starting BeatSync Studio Server..."
echo "Open browser at: http://localhost:8000"
./venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
