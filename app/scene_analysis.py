"""Smart source scanning for clip selection.

One fast ffmpeg pass per B-roll clip finds shot boundaries (scene-change
score) and black frames. The planner then picks segment start points inside a
single shot and away from black frames, instead of blind random offsets.
Results are cached in a JSON sidecar next to the media file, keyed by mtime.
"""
import json
import os
import re
import subprocess
from typing import Dict, List, Tuple

from app.ffmpeg_engine import ffmpeg_exe, probe_media

Window = Tuple[float, float]

SCENE_THRESHOLD = 0.30
BLACK_MIN_DURATION = 0.25
SHOT_EDGE_MARGIN = 0.15   # avoid starting a segment right on a shot boundary
MIN_WINDOW_LENGTH = 0.4

_BLACK_RE = re.compile(r"black_start:([\d.]+)\s+black_end:([\d.]+)")
_PTS_RE = re.compile(r"pts_time:([\d.]+)")


def _sidecar_path(path: str) -> str:
    return path + ".scan.json"


def _scan_with_ffmpeg(path: str, duration: float) -> Dict:
    """Run the combined blackdetect + scene-change pass and parse stderr."""
    cmd = [
        ffmpeg_exe(), "-hide_banner", "-i", path, "-an",
        "-vf",
        (f"scale=160:-2,blackdetect=d={BLACK_MIN_DURATION}:pix_th=0.10,"
         f"select='gt(scene\\,{SCENE_THRESHOLD})',showinfo"),
        "-f", "null", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    info = proc.stderr or ""

    black = [(float(a), float(b)) for a, b in _BLACK_RE.findall(info)]
    boundaries = sorted({float(t) for t in _PTS_RE.findall(info)
                         if 0.0 < float(t) < duration})

    edges = [0.0] + boundaries + [duration]
    shots = [(edges[i], edges[i + 1]) for i in range(len(edges) - 1)
             if edges[i + 1] - edges[i] > 0.01]
    return {"duration": duration, "shots": shots, "black": black}


def _subtract_intervals(window: Window, holes: List[Window]) -> List[Window]:
    """Remove hole intervals from a window, returning the remaining pieces."""
    pieces = [window]
    for h_start, h_end in holes:
        next_pieces: List[Window] = []
        for start, end in pieces:
            if h_end <= start or h_start >= end:
                next_pieces.append((start, end))
                continue
            if h_start > start:
                next_pieces.append((start, h_start))
            if h_end < end:
                next_pieces.append((h_end, end))
        pieces = next_pieces
    return pieces


def analyze_source(path: str) -> Dict:
    """Shot list, black intervals, and 'good' windows for one clip (cached)."""
    sidecar = _sidecar_path(path)
    try:
        mtime = os.path.getmtime(path)
        with open(sidecar, "r", encoding="utf-8") as fh:
            cached = json.load(fh)
        if cached.get("mtime") == mtime:
            return cached
    except (OSError, ValueError):
        mtime = os.path.getmtime(path)

    duration = probe_media(path)["duration"]
    scan = _scan_with_ffmpeg(path, duration)

    windows: List[Window] = []
    for start, end in scan["shots"]:
        shot = (start + SHOT_EDGE_MARGIN, end - SHOT_EDGE_MARGIN)
        if shot[1] - shot[0] < MIN_WINDOW_LENGTH:
            continue
        for piece in _subtract_intervals(shot, scan["black"]):
            if piece[1] - piece[0] >= MIN_WINDOW_LENGTH:
                windows.append((round(piece[0], 3), round(piece[1], 3)))

    result = {
        "mtime": mtime,
        "duration": duration,
        "shots": scan["shots"],
        "black": scan["black"],
        "windows": windows,
    }
    try:
        with open(sidecar, "w", encoding="utf-8") as fh:
            json.dump(result, fh)
    except OSError:
        pass
    return result


def good_windows(paths: List[str]) -> List[List[Window]]:
    """Per-source lists of usable (start, end) windows; [] means no data."""
    all_windows: List[List[Window]] = []
    for path in paths:
        try:
            analysis = analyze_source(path)
            all_windows.append([tuple(w) for w in analysis.get("windows", [])])
        except Exception as err:
            print(f"Scene scan skipped for {path}: {err}")
            all_windows.append([])
    return all_windows
