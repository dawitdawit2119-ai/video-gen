"""Render dispatch and the MoviePy fallback engine.

The primary render path is the native ffmpeg engine (fast, real xfade
transitions). MoviePy (2.x API) is kept as a fallback and for environments
where ffmpeg filter graphs are unavailable. Both engines share the same
segment plan, so cuts always land exactly on the beats.
"""
import os
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np

from app import ffmpeg_engine
from app.analysis import detect_beats  # re-exported for API compatibility
from app.planning import QUALITY_PRESETS, plan_segments, target_size

__all__ = ["detect_beats", "extract_audio_from_video", "render_beat_synced_video", "generate_thumbnail"]

ProgressCallback = Optional[Callable[[float, str], None]]


def generate_thumbnail(video_path: str, thumb_path: str) -> bool:
    """Generate a 320px JPEG thumbnail frame from a video file."""
    try:
        import subprocess
        from app.ffmpeg_engine import ffmpeg_exe
        cmd = [
            ffmpeg_exe(), "-y", "-ss", "1.0", "-i", video_path,
            "-vframes", "1", "-vf", "scale=320:-2", "-q:v", "4", thumb_path
        ]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if res.returncode == 0 and os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
            return True
        cmd[3] = "0.0"
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return res.returncode == 0 and os.path.exists(thumb_path)
    except Exception:
        return False


def extract_audio_from_video(video_path: str, output_audio_path: str) -> Dict[str, Any]:
    """Extract the embedded audio stream from a video file (ffmpeg)."""
    return ffmpeg_engine.extract_audio(video_path, output_audio_path)


def render_beat_synced_video(
    audio_path: str,
    video_paths: Sequence[str],
    beat_times: Sequence[float],
    output_path: str,
    transition_type: str = "mixed",
    transition_duration: float = 0.5,
    aspect_ratio: str = "9:16",
    color_filter: str = "none",
    randomize_clips: bool = True,
    quality: str = "high",
    seed: Optional[int] = None,
    segment_clips: Optional[Sequence[Optional[int]]] = None,
    beat_effect: str = "none",
    speed_ramp: bool = False,
    smart_selection: bool = True,
    sync_source_index: Optional[int] = None,
    master_weight: float = 0.6,
    unique_broll: bool = True,
    clip_order: Optional[Sequence[int]] = None,
    text_overlay: Optional[Dict[str, Any]] = None,
    audio_volume: float = 1.0,
    audio_fade_in: float = 0.0,
    audio_fade_out: float = 0.8,
    bg_mode: str = "none",
    bg_color: str = "#0f172a",
    chroma_color: str = "#00FF00",
    bg_target: str = "master_only",
    bg_image_filename: Optional[str] = None,
    progress_callback: ProgressCallback = None,
) -> Dict[str, Any]:
    """Render a beat-synced montage, preferring the ffmpeg engine.

    RENDER_ENGINE env var: "auto" (default), "ffmpeg", or "moviepy".
    """
    if not video_paths:
        raise ValueError("At least one video clip must be provided.")
    if len(beat_times) < 2:
        raise ValueError("At least two beat timestamps are required.")

    kwargs = dict(
        audio_path=audio_path,
        video_paths=list(video_paths),
        beat_times=list(beat_times),
        output_path=output_path,
        transition_type=transition_type,
        transition_duration=transition_duration,
        aspect_ratio=aspect_ratio,
        color_filter=color_filter,
        randomize_clips=randomize_clips,
        quality=quality,
        seed=seed,
        segment_clips=segment_clips,
        beat_effect=beat_effect,
        speed_ramp=speed_ramp,
        smart_selection=smart_selection,
        sync_source_index=sync_source_index,
        master_weight=master_weight,
        unique_broll=unique_broll,
        clip_order=clip_order,
        text_overlay=text_overlay,
        audio_volume=audio_volume,
        audio_fade_in=audio_fade_in,
        audio_fade_out=audio_fade_out,
        bg_mode=bg_mode,
        bg_color=bg_color,
        chroma_color=chroma_color,
        bg_target=bg_target,
        bg_image_filename=bg_image_filename,
        progress_callback=progress_callback,
    )

    engine = (os.getenv("RENDER_ENGINE") or "auto").lower()
    if engine in ("auto", "ffmpeg"):
        try:
            return ffmpeg_engine.render_ffmpeg(**kwargs)
        except Exception as err:
            if engine == "ffmpeg":
                raise
            print(f"ffmpeg engine failed, falling back to MoviePy: {err}")
    return _render_moviepy(**kwargs)


# ---------------------------------------------------------------------------
# MoviePy fallback engine (MoviePy >= 2.0 API)
# ---------------------------------------------------------------------------

def _color_filter_frame(filter_name: str):
    """Frame transformer implementing the color grade in numpy (fallback only)."""
    def transform(image):
        img = image.astype(float)
        if filter_name == "cinematic":
            img = np.clip((img - 128) * 1.22 + 128, 0, 255)
            img[:, :, 0] = np.clip(img[:, :, 0] * 1.08, 0, 255)
            img[:, :, 2] = np.clip(img[:, :, 2] * 0.92, 0, 255)
        elif filter_name == "cyberpunk":
            img[:, :, 0] = np.clip(img[:, :, 0] * 1.15, 0, 255)
            img[:, :, 1] = np.clip(img[:, :, 1] * 0.85, 0, 255)
            img[:, :, 2] = np.clip(img[:, :, 2] * 1.20, 0, 255)
        elif filter_name == "vintage":
            r = img[:, :, 0] * 0.393 + img[:, :, 1] * 0.769 + img[:, :, 2] * 0.189
            g = img[:, :, 0] * 0.349 + img[:, :, 1] * 0.686 + img[:, :, 2] * 0.168
            b = img[:, :, 0] * 0.272 + img[:, :, 1] * 0.534 + img[:, :, 2] * 0.131
            img = np.dstack([np.clip(r, 0, 255), np.clip(g, 0, 255), np.clip(b, 0, 255)])
        elif filter_name == "vibrant":
            img = np.clip((img - 128) * 1.35 + 128, 0, 255)
        elif filter_name == "monochrome":
            gray = 0.299 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.114 * img[:, :, 2]
            img = np.dstack([gray, gray, gray])
        return img.astype("uint8")
    return transform


def _crop_to_canvas(clip, width: int, height: int):
    w, h = clip.size
    target_ratio = width / height
    if w / h > target_ratio:
        new_w = int(h * target_ratio)
        clip = clip.cropped(x1=(w - new_w) / 2, x2=(w + new_w) / 2)
    else:
        new_h = int(w / target_ratio)
        clip = clip.cropped(y1=(h - new_h) / 2, y2=(h + new_h) / 2)
    return clip.resized((width, height))


def _transition_effect(vfx_mod, name: Optional[str], td: float):
    """Map an engine-agnostic transition name to a MoviePy effect."""
    if name == "fade_black":
        return vfx_mod.FadeIn(td)
    if name == "fade_white":
        return vfx_mod.FadeIn(td, initial_color=[255, 255, 255])
    # crossfade and every wipe/slide style MoviePy lacks degrade to a crossfade
    return vfx_mod.CrossFadeIn(td)


def _flash_transform(beat_times: Sequence[float]):
    """Per-frame brightness pulse on beat hits (fallback beat effect)."""
    hits = np.array([b for b in beat_times[1:-1]])

    def transform(get_frame, t):
        frame = get_frame(t)
        if hits.size == 0:
            return frame
        deltas = t - hits
        active = deltas[(deltas >= 0) & (deltas < 0.4)]
        if active.size == 0:
            return frame
        boost = 1.0 + 0.35 * float(np.exp(-18 * active.min()))
        return np.clip(frame.astype(np.float32) * boost, 0, 255).astype("uint8")
    return transform


def _render_moviepy(
    audio_path, video_paths, beat_times, output_path,
    transition_type, transition_duration, aspect_ratio, color_filter,
    randomize_clips, quality, seed, segment_clips,
    beat_effect, speed_ramp, smart_selection, sync_source_index,
    master_weight=0.6, unique_broll=True, clip_order=None,
    text_overlay=None, audio_volume=1.0, audio_fade_in=0.0, audio_fade_out=0.8,
    bg_mode="none", bg_color="#0f172a", chroma_color="#00FF00", bg_target="master_only",
    bg_image_filename=None, progress_callback=None, **_kwargs,
) -> Dict[str, Any]:
    from moviepy import (AudioFileClip, CompositeVideoClip, VideoFileClip,
                         afx, concatenate_videoclips, vfx)

    if progress_callback:
        progress_callback(5.0, "Loading video & audio assets...")

    source_windows = None
    if smart_selection:
        try:
            from app.scene_analysis import good_windows
            source_windows = good_windows(list(video_paths))
        except Exception as err:
            print(f"Scene scan unavailable: {err}")

    sources: List[VideoFileClip] = []
    loaded_windows = []
    sync_source = None
    quality_cfg = QUALITY_PRESETS.get(quality, QUALITY_PRESETS["standard"])
    width = height = None
    for idx, vp in enumerate(video_paths):
        try:
            clip = VideoFileClip(vp)
            if width is None:
                width, height = target_size(aspect_ratio, quality, clip.size)
            clip = _crop_to_canvas(clip, width, height)
            if color_filter != "none":
                clip = clip.image_transform(_color_filter_frame(color_filter))
            if idx == sync_source_index:
                sync_source = len(sources)  # remap past any failed loads
            sources.append(clip)
            loaded_windows.append(
                source_windows[idx] if source_windows else [])
        except Exception as err:
            print(f"Error loading clip {vp}: {err}")

    if not sources:
        raise ValueError("Could not load any valid video clips.")

    audio_clip = None
    try:
        # Speed ramps are an ffmpeg-engine feature; the fallback plans without
        # them so segment lengths stay exact.
        plan = plan_segments(
            beat_times, [c.duration for c in sources],
            transition_type=transition_type,
            transition_duration=transition_duration,
            randomize_clips=randomize_clips,
            seed=seed,
            segment_clips=segment_clips,
            source_windows=loaded_windows if any(loaded_windows) else None,
            speed_ramp=False,
            sync_source=sync_source,
        )
        td = plan.transition_duration

        layers = []
        n = len(plan.segments)
        for seg in plan.segments:
            src = sources[seg.source]
            if seg.loop:
                repeats = int(seg.length // src.duration) + 1
                src = concatenate_videoclips([src] * repeats)
            sub = src.subclipped(seg.src_start, seg.src_start + seg.length)
            sub = sub.with_start(seg.out_start)
            if seg.transition and td > 0:
                sub = sub.with_effects([_transition_effect(vfx, seg.transition, td)])
            layers.append(sub)
            if progress_callback:
                progress_callback(10.0 + (seg.index / max(1, n)) * 50.0,
                                  f"Cutting segment {seg.index + 1}/{n}...")

        final_video = CompositeVideoClip(layers, size=(width, height))

        if beat_effect != "none":
            # The fallback approximates every beat effect as a flash pulse.
            final_video = final_video.transform(_flash_transform(plan.beats))

        audio_clip = AudioFileClip(audio_path)
        total = min(plan.total_duration, audio_clip.duration)
        final_video = final_video.subclipped(0, total)
        track = audio_clip.subclipped(0, total).with_effects([afx.AudioFadeOut(0.8)])
        final_video = final_video.with_audio(track)

        if progress_callback:
            progress_callback(70.0, "Encoding final MP4 video...")

        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        final_video.write_videofile(
            output_path,
            codec="libx264",
            audio_codec="aac",
            fps=quality_cfg["fps"],
            preset=quality_cfg["preset"],
            ffmpeg_params=["-crf", str(quality_cfg["crf"]),
                           "-pix_fmt", "yuv420p", "-movflags", "+faststart"],
            threads=os.cpu_count() or 4,
            logger=None,
        )

        if progress_callback:
            progress_callback(100.0, "Video rendering complete!")

        return {
            "success": True,
            "engine": "moviepy",
            "output_path": output_path,
            "filename": os.path.basename(output_path),
            "duration": round(total, 2),
            "segment_count": len(plan.segments),
            "seed": plan.seed,
            "resolution": f"{width}x{height}",
        }
    finally:
        if audio_clip is not None:
            try:
                audio_clip.close()
            except Exception:
                pass
        for clip in sources:
            try:
                clip.close()
            except Exception:
                pass
