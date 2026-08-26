"""Shared render planning: segment timing, transition selection, quality presets.

The timing model keeps every cut exactly on its beat: each segment is padded by
half the transition duration on each interior side, and transitions are centered
on the beat boundary. Output timeline positions therefore never drift, no matter
how many cuts there are.
"""
import random
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

# Engine-agnostic transition names -> mapped by engines (ffmpeg xfade / moviepy)
MIXED_TRANSITION_POOL = [
    "crossfade",
    "dissolve",
    "fade_black",
    "fade_white",
    "fade_gray",
    "fadefast",
    "fadeslow",
    "zoomin",
    "squeezeh",
    "squeezev",
    "pixelize",
    "hblur",
    "radial",
    "hlwind",
    "hrwind",
    "vuwind",
    "vdwind",
    "wipe_left",
    "wipe_right",
    "wipe_up",
    "wipe_down",
    "wipe_tl",
    "wipe_tr",
    "wipe_bl",
    "wipe_br",
    "slide_left",
    "slide_right",
    "slide_up",
    "slide_down",
    "smooth_left",
    "smooth_right",
    "smooth_up",
    "smooth_down",
    "cover_left",
    "cover_right",
    "cover_up",
    "cover_down",
    "reveal_left",
    "reveal_right",
    "reveal_up",
    "reveal_down",
    "rect_crop",
    "circle_crop",
    "circleopen",
    "circleclose",
    "vertopen",
    "vertclose",
    "horzopen",
    "horzclose",
    "hlslice",
    "hrslice",
    "vuslice",
    "vdslice",
    "diag_tl",
    "diag_tr",
    "diag_bl",
    "diag_br",
]

TRANSITION_CATEGORIES = {
    "seamless_morph": ["dissolve", "fadeslow", "crossfade", "hblur", "distance"],
    "whip_pan": ["hlwind", "hrwind", "vuwind", "vdwind", "hblur"],
    "zoom_in_out": ["zoomin", "zoomout", "squeezeh", "squeezev"],
    "match_cut": ["circle_crop", "rect_crop", "distance", "vertopen"],
    "light_leak": ["fade_white", "fadefast", "crossfade"],
    "glitch": ["pixelize", "radial", "hblur"],
    "invisible_cut": ["cover_left", "cover_right", "cover_up", "cover_down", "reveal_left", "reveal_right", "reveal_up", "reveal_down"],
    "mixed": MIXED_TRANSITION_POOL,
    "crossfade": ["crossfade", "dissolve", "fadefast", "fadeslow"],
    "fade": ["fade_black", "fade_white", "fade_gray"],
}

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
    "high": {"height": 1080, "preset": "faster", "crf": 22, "fps": 30},
    "ultra": {"height": 2160, "preset": "faster", "crf": 20, "fps": 30},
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
    sync_source: Optional[int] = None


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
    transition_type: str = "seamless_morph",
    transition_duration: float = 0.5,
    randomize_clips: bool = True,
    seed: Optional[int] = None,
    segment_clips: Optional[Sequence[Optional[int]]] = None,
    source_windows: Optional[Sequence[Sequence[Tuple[float, float]]]] = None,
    speed_ramp: bool = False,
    sync_source: Optional[int] = None,
    master_weight: float = 0.6,
    unique_broll: bool = True,
    clip_order: Optional[Sequence[int]] = None,
) -> RenderPlan:
    """Build a deterministic cut plan mapping beat intervals to source sub-clips."""
    if not source_durations:
        raise ValueError("At least one video clip must be provided.")

    beat_origin = min(float(b) for b in beat_times)
    beats = normalize_beats(beat_times)
    durations = [beats[i + 1] - beats[i] for i in range(len(beats) - 1)]
    n_sources = len(source_durations)

    transition_pool = TRANSITION_CATEGORIES.get(transition_type, TRANSITION_CATEGORIES.get("seamless_morph"))

    if transition_type == "none" or transition_duration <= 0 or len(durations) < 2:
        td = 0.0
    else:
        td = min(transition_duration, MAX_TRANSITION_DURATION, 0.45 * min(durations))

    if seed is None:
        seed = random.randrange(2**31)
    rng = random.Random(seed)

    segments: List[Segment] = []
    last = len(durations) - 1

    # Order of B-roll clips if custom clip_order is provided
    if clip_order and len(clip_order) > 0:
        broll_sources = [c for c in clip_order if 0 <= c < n_sources and c != sync_source]
    else:
        broll_sources = [idx for idx in range(n_sources) if idx != sync_source]
    if not broll_sources:
        broll_sources = list(range(n_sources))

    used_broll_set = set()

    for i, dur in enumerate(durations):
        pre = td / 2 if i > 0 else 0.0
        post = td / 2 if i < last else 0.0
        length = dur + pre + post

        # Source selection: explicit per-cut assignment wins, then master weight & unique B-roll tracking
        source = None
        if segment_clips and i < len(segment_clips) and segment_clips[i] is not None:
            requested = int(segment_clips[i])
            if 0 <= requested < n_sources:
                source = requested

        if source is None:
            prev_source = segments[-1].source if segments else None
            if sync_source is not None and n_sources > 1:
                # Prevent back-to-back master-to-master jump cuts
                if prev_source == sync_source:
                    roll_master = 1.0
                elif i == 0:
                    roll_master = 0.0
                else:
                    roll_master = rng.random()

                if roll_master < master_weight:
                    source = sync_source
                else:
                    clean_broll = [b for b in broll_sources if b != prev_source and (not source_windows or (b < len(source_windows) and source_windows[b]))]
                    pool_broll = clean_broll if clean_broll else [b for b in broll_sources if b != prev_source] or broll_sources

                    available = [b for b in pool_broll if b not in used_broll_set]
                    if not available:
                        used_broll_set.clear()
                        available = list(pool_broll)
                    source = rng.choice(available) if randomize_clips else available[i % len(available)]
                    if unique_broll:
                        used_broll_set.add(source)
            else:
                clean_broll = [b for b in broll_sources if b != prev_source and (not source_windows or (b < len(source_windows) and source_windows[b]))]
                pool_broll = clean_broll if clean_broll else [b for b in broll_sources if b != prev_source] or broll_sources

                available = [b for b in pool_broll if b not in used_broll_set]
                if not available:
                    used_broll_set.clear()
                    available = list(pool_broll)
                source = rng.choice(available) if randomize_clips else available[i % len(available)]
                if unique_broll:
                    used_broll_set.add(source)

        ramp_roll = rng.random()
        ramp = speed_ramp and ramp_roll < RAMP_PROBABILITY
        src_dur = float(source_durations[source])
        src_length = length * (1 + RAMP_EXTRA) if ramp else length
        if ramp and src_dur < src_length:
            ramp = False
            src_length = length

        # Timeline-locked cut from the soundtrack's master video
        out_start = beats[i] - pre
        aligned = False
        if sync_source is not None and source == sync_source:
            sync_start = beat_origin + out_start
            overshoot = sync_start + length - src_dur
            if 0 < overshoot <= 0.1:
                sync_start -= overshoot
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
        elif transition_type == "none":
            transition = None
        else:
            transition = rng.choice(transition_pool)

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
        transition_duration=round(td, 3),
        total_duration=round(beats[-1], 3),
        seed=seed,
        sync_source=sync_source,
    )
