"""Shared render planning: segment timing, transition selection, quality presets.

The timing model keeps every cut exactly on its beat: each segment is padded by
half the transition duration on each interior side, and transitions are centered
on the beat boundary. Output timeline positions therefore never drift, no matter
how many cuts there are.
"""
import random
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

# Transition names are engine-agnostic; each engine maps them to what it supports.
MIXED_TRANSITION_POOL = [
    "crossfade",
    "fade_black",
    "fade_white",
    "wipe_left",
    "wipe_right",
    "slide_up",
    "slide_down",
    "circle_open",
    "smooth_left",
    "smooth_right",
]

TRANSITION_ALIASES = {
    "fade": "fade_black",
    "flash": "fade_white",
}

MAX_TRANSITION_DURATION = 0.6
MIN_SEGMENT_DURATION = 0.05

# Speed ramp: a ramped segment plays its opening at 2x, consuming extra source.
RAMP_EXTRA = 0.3          # extra source length as a fraction of output length
RAMP_FAST_PORTION = 0.6   # fraction of *source* consumed by the 2x opening
RAMP_PROBABILITY = 0.4    # chance a segment gets ramped when ramps are enabled

QUALITY_PRESETS: Dict[str, Dict] = {
    "preview": {"height": 480, "preset": "ultrafast", "crf": 28, "fps": 24},
    "standard": {"height": 720, "preset": "veryfast", "crf": 23, "fps": 30},
    "high": {"height": 1080, "preset": "medium", "crf": 20, "fps": 30},
    "ultra": {"height": 2160, "preset": "medium", "crf": 18, "fps": 30},
}

ASPECT_RATIOS = {"16:9", "9:16", "1:1", "original"}
COLOR_FILTERS = {"none", "cinematic", "cyberpunk", "vintage", "vibrant", "monochrome"}
BEAT_EFFECTS = {"none", "flash", "zoom", "shake", "mixed"}


def _even(value: float) -> int:
    return max(2, 2 * round(value / 2))


def target_size(aspect_ratio: str, quality: str = "standard",
                source_size: Optional[Tuple[int, int]] = None) -> Tuple[int, int]:
    """Output canvas (width, height) for an aspect ratio at a quality preset."""
    h = QUALITY_PRESETS.get(quality, QUALITY_PRESETS["standard"])["height"]
    if aspect_ratio == "9:16":
        return h, _even(h * 16 / 9)
    if aspect_ratio == "1:1":
        return h, h
    if aspect_ratio == "original" and source_size:
        sw, sh = source_size
        if sw and sh:
            scale = h / min(sw, sh)
            return _even(sw * scale), _even(sh * scale)
    return _even(h * 16 / 9), h


@dataclass
class Segment:
    index: int          # cut number
    source: int         # index into the video source list
    src_start: float    # where to start reading in the source clip
    length: float       # padded OUTPUT length (core duration + transition padding)
    out_start: float    # placement on the output timeline
    duration: float     # core beat-interval duration
    transition: Optional[str] = None  # transition INTO this segment (None = first)
    loop: bool = False  # source is shorter than needed and must loop
    ramp: bool = False  # opening plays at 2x (speed ramp into the cut)
    src_length: float = 0.0  # source media consumed (== length unless ramped)
    aligned: bool = False  # timeline-locked to the soundtrack's master video


@dataclass
class RenderPlan:
    beats: List[float] = field(default_factory=list)
    segments: List[Segment] = field(default_factory=list)
    transition_duration: float = 0.0
    total_duration: float = 0.0
    seed: Optional[int] = None


def normalize_beats(beat_times: Sequence[float]) -> List[float]:
    """Sort, dedupe, zero-base, and drop boundaries that make sub-50ms segments."""
    beats = sorted(set(round(float(b), 3) for b in beat_times))
    if len(beats) < 2:
        raise ValueError("At least two beat timestamps are required.")
    origin = beats[0]
    beats = [b - origin for b in beats]
    kept = [beats[0]]
    for b in beats[1:]:
        if b - kept[-1] >= MIN_SEGMENT_DURATION:
            kept.append(b)
    if len(kept) < 2:
        raise ValueError("Beat timestamps are too close together to cut on.")
    return kept


def _pick_start_in_windows(rng: random.Random, windows, needed: float):
    """Pick a start inside a usable window that fits `needed` seconds, weighted
    by window length. Returns None when no window is large enough."""
    fitting = [(s, e) for s, e in windows if e - s >= needed]
    if not fitting:
        return None
    total = sum(e - s - needed for s, e in fitting) or 1e-6
    roll = rng.uniform(0, total)
    for s, e in fitting:
        span = e - s - needed
        if roll <= span:
            return s + roll
        roll -= span
    return fitting[-1][0]


def plan_segments(
    beat_times: Sequence[float],
    source_durations: Sequence[float],
    transition_type: str = "mixed",
    transition_duration: float = 0.5,
    randomize_clips: bool = True,
    seed: Optional[int] = None,
    segment_clips: Optional[Sequence[Optional[int]]] = None,
    source_windows: Optional[Sequence[Sequence[Tuple[float, float]]]] = None,
    speed_ramp: bool = False,
    sync_source: Optional[int] = None,
) -> RenderPlan:
    """Build a deterministic cut plan mapping beat intervals to source sub-clips.

    ``source_windows`` (per-source lists of good (start, end) intervals from
    scene analysis) steers segment starts away from shot boundaries and black
    frames. ``speed_ramp`` marks a share of segments to open at 2x speed.

    ``sync_source`` names the source the soundtrack was extracted from (the
    "master" video). Segments cut from it are timeline-locked: source second N
    plays at output second N, so speech, lip movement, and burned-in subtitles
    stay perfectly in sync with the audio. Aligned segments never ramp, loop,
    or move to scene-analysis windows — any of those would break the sync.
    """
    if not source_durations:
        raise ValueError("At least one video clip must be provided.")

    # Beats are zero-based for the output timeline; the origin maps output
    # time back to soundtrack (and therefore master-video) time.
    beat_origin = min(float(b) for b in beat_times)
    beats = normalize_beats(beat_times)
    durations = [beats[i + 1] - beats[i] for i in range(len(beats) - 1)]
    n_sources = len(source_durations)

    transition_type = TRANSITION_ALIASES.get(transition_type, transition_type)
    if transition_type == "none" or transition_duration <= 0 or len(durations) < 2:
        td = 0.0
    else:
        td = min(transition_duration, MAX_TRANSITION_DURATION, 0.45 * min(durations))

    if seed is None:
        seed = random.randrange(2**31)
    rng = random.Random(seed)

    segments: List[Segment] = []
    last = len(durations) - 1
    for i, dur in enumerate(durations):
        pre = td / 2 if i > 0 else 0.0
        post = td / 2 if i < last else 0.0
        length = dur + pre + post

        # Source selection: explicit per-cut assignment wins, then seeded
        # random, then round-robin.
        source = None
        if segment_clips and i < len(segment_clips) and segment_clips[i] is not None:
            requested = int(segment_clips[i])
            if 0 <= requested < n_sources:
                source = requested
        if source is None:
            source = rng.randrange(n_sources) if randomize_clips else i % n_sources

        # Consume the seeded roll unconditionally so toggling ramps on/off
        # does not reshuffle every other segment for the same seed.
        ramp_roll = rng.random()
        ramp = speed_ramp and ramp_roll < RAMP_PROBABILITY
        src_dur = float(source_durations[source])
        src_length = length * (1 + RAMP_EXTRA) if ramp else length
        if ramp and src_dur < src_length:
            ramp = False
            src_length = length

        # Timeline-locked cut from the soundtrack's master video: play the
        # exact source range that the audio covers at this position.
        out_start = beats[i] - pre
        aligned = False
        if sync_source is not None and source == sync_source:
            sync_start = beat_origin + out_start
            overshoot = sync_start + length - src_dur
            if 0 < overshoot <= 0.1:
                sync_start -= overshoot  # float/encode drift, imperceptible
            if 0.0 <= sync_start and sync_start + length <= src_dur + 0.01:
                aligned = True
                ramp = False
                src_length = length

        windows = None if aligned else (
            source_windows[source]
            if source_windows and source < len(source_windows) else None)
        src_start = sync_start if aligned else None
        loop = False
        if not aligned and windows:
            src_start = _pick_start_in_windows(rng, windows, src_length)
        if src_start is None:
            if src_dur > src_length + 0.01:
                src_start = rng.uniform(0, src_dur - src_length)
            else:
                src_start = 0.0
                loop = src_dur < src_length
                if loop and ramp:
                    ramp = False
                    src_length = length
                    loop = src_dur < src_length

        if i == 0 or td <= 0:
            transition = None
        elif transition_type == "mixed":
            transition = rng.choice(MIXED_TRANSITION_POOL)
        else:
            transition = transition_type

        segments.append(Segment(
            index=i,
            source=source,
            src_start=round(src_start, 3),
            length=round(length, 3),
            out_start=round(out_start, 3),
            duration=round(dur, 3),
            transition=transition,
            loop=loop,
            ramp=ramp,
            src_length=round(src_length, 3),
            aligned=aligned,
        ))

    return RenderPlan(
        beats=beats,
        segments=segments,
        transition_duration=td,
        total_duration=beats[-1],
        seed=seed,
    )
