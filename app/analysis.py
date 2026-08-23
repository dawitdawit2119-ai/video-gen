"""Audio analysis: onset/beat detection with per-onset strength scores.

librosa is imported lazily so the rest of the app (including the ffmpeg render
engine) works even where librosa is unavailable; a fixed-grid fallback is used
in that case.
"""
from typing import Any, Dict, List, Optional

from app.ffmpeg_engine import probe_media


ANALYSIS_MODES = {"auto", "every_beat", "every_bar", "drops"}


def detect_beats(audio_path: str, min_interval: float = 1.0,
                 max_cuts: Optional[int] = None,
                 mode: str = "auto") -> Dict[str, Any]:
    """Detect musical cut points.

    Modes: "auto" (onsets + beats with min_interval), "every_beat" /
    "every_bar" (tempo-grid cuts), "drops" (only the strongest hits).
    Returns the selected ``beat_times`` plus the full list of onset
    ``candidates`` as ``[time, strength]`` pairs (strength normalized 0..1) so
    the UI can offer snapping and re-selection without re-analyzing.
    """
    if mode not in ANALYSIS_MODES:
        mode = "auto"
    try:
        return _detect_with_librosa(audio_path, min_interval, max_cuts, mode)
    except Exception as err:
        print(f"Beat detection error, using fixed grid fallback: {err}")
        return _fixed_grid_fallback(audio_path, min_interval, error=str(err))


def _detect_with_librosa(audio_path: str, min_interval: float,
                         max_cuts: Optional[int], mode: str) -> Dict[str, Any]:
    import librosa
    import numpy as np

    y, sr = librosa.load(audio_path, sr=None)
    duration = float(librosa.get_duration(y=y, sr=sr))

    onset_env = librosa.onset.onset_strength(y=y, sr=sr)
    env_max = float(onset_env.max()) or 1.0

    tempo, beat_frames = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr)
    if isinstance(tempo, np.ndarray):
        bpm = float(tempo[0]) if tempo.size > 0 else 120.0
    else:
        bpm = float(tempo)

    onset_frames = librosa.onset.onset_detect(
        onset_envelope=onset_env, sr=sr, backtrack=True, units="frames"
    )

    # Candidate pool: beat-tracker beats + raw onsets, scored by envelope energy.
    all_frames = sorted(set(beat_frames.tolist()) | set(onset_frames.tolist()))
    frame_strength = {
        f: float(onset_env[min(f, len(onset_env) - 1)]) / env_max for f in all_frames
    }
    times = librosa.frames_to_time(all_frames, sr=sr)
    candidates = [
        [round(float(t), 3), round(frame_strength[f], 3)]
        for f, t in zip(all_frames, times)
    ]

    candidates_pool = candidates
    if mode == "every_beat" and bpm > 0:
        min_interval = max(0.2, (60.0 / bpm) * 0.9)
    elif mode == "every_bar" and bpm > 0:
        min_interval = max(0.8, (240.0 / bpm) * 0.9)
    elif mode == "drops":
        # Keep only the strongest hits: top quartile by onset energy.
        strengths = sorted(s for _, s in candidates)
        if strengths:
            threshold = strengths[int(len(strengths) * 0.75)]
            candidates_pool = [c for c in candidates if c[1] >= threshold] or candidates
        min_interval = max(1.0, min_interval)

    selected = _select_beats(candidates_pool, duration, min_interval, max_cuts)
    selected = _snap_to_quiet_points(selected, y, sr)
    return _result(bpm, duration, selected, candidates)


def _snap_to_quiet_points(beats: List[float], y, sr,
                          window: float = 0.12) -> List[float]:
    """Nudge each interior cut to the lowest-energy moment nearby.

    Beats detected on onsets sit right where a sound STARTS; cutting a few
    frames earlier — in the dip before the hit — keeps spoken words and
    musical notes intact across the cut. A snap is only taken when it
    preserves ordering and a minimum gap; otherwise the original time stays.
    """
    if len(beats) < 3:
        return beats

    import librosa
    import numpy as np

    hop = 512
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    frame_times = librosa.frames_to_time(np.arange(len(rms)), sr=sr, hop_length=hop)

    min_gap = 0.15
    snapped = [beats[0]]
    for original in beats[1:-1]:
        candidate = original
        lo = int(np.searchsorted(frame_times, original - window))
        hi = int(np.searchsorted(frame_times, original + window))
        if hi > lo:
            quietest = float(frame_times[lo + int(np.argmin(rms[lo:hi]))])
            if quietest - snapped[-1] >= min_gap and quietest < beats[-1] - min_gap:
                candidate = round(quietest, 2)
        if candidate - snapped[-1] < min_gap:
            candidate = original  # snap collided with the previous cut
        if candidate - snapped[-1] >= 0.05:
            snapped.append(candidate)
    snapped.append(beats[-1])
    return snapped


def _result(bpm: float, duration: float, selected: List[float],
            candidates: List[List[float]]) -> Dict[str, Any]:
    return {
        "success": True,
        "bpm": round(bpm, 1),
        "duration": round(duration, 2),
        "beat_times": selected,
        "beat_count": len(selected),
        "candidates": candidates[:600],
    }


def _select_beats(candidates: List[List[float]], duration: float,
                  min_interval: float, max_cuts: Optional[int]) -> List[float]:
    """Greedy min-interval pass, then keep only the strongest markers if capped."""
    picked: List[List[float]] = []
    last = -min_interval
    for t, strength in candidates:
        if t < min_interval / 2:
            continue  # too close to the forced 0.0 start marker
        if t - last >= min_interval:
            picked.append([t, strength])
            last = t

    if max_cuts is not None and max_cuts >= 1 and len(picked) + 1 > max_cuts:
        # Interior markers count is (cuts - 1); keep the strongest ones in order.
        keep = sorted(picked, key=lambda c: c[1], reverse=True)[:max_cuts - 1]
        picked = sorted(keep, key=lambda c: c[0])

    beats = [0.0] + [round(t, 2) for t, _ in picked]
    if duration - beats[-1] > 0.5:
        beats.append(round(duration, 2))
    return beats


def _fixed_grid_fallback(audio_path: str, min_interval: float,
                         error: Optional[str] = None) -> Dict[str, Any]:
    duration = 30.0
    try:
        duration = probe_media(audio_path)["duration"] or 30.0
    except Exception:
        pass

    interval = max(min_interval, 2.0)
    times = [round(i * interval, 2) for i in range(int(duration // interval) + 1)]
    if times[-1] < duration:
        times.append(round(duration, 2))

    return {
        "success": False,
        "error": error,
        "bpm": 120.0,
        "duration": round(duration, 2),
        "beat_times": times,
        "beat_count": len(times),
        "candidates": [[t, 0.5] for t in times],
    }
