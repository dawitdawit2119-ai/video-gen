"""Native ffmpeg render engine.

Builds a single ffmpeg filter graph (scale/crop -> xfade transitions -> color
grade) and encodes in one pass. This is dramatically faster than per-frame
Python processing and gives real GPU-decodable transitions with exact,
beat-centered timing.
"""
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from app.planning import QUALITY_PRESETS, plan_segments, target_size

ProgressCallback = Optional[Callable[[float, str], None]]

# Engine-agnostic transition names -> ffmpeg xfade transition names.
XFADE_TRANSITIONS = {
    # Fades & Blends
    "crossfade": "fade",
    "dissolve": "dissolve",
    "fade_black": "fadeblack",
    "fade_white": "fadewhite",
    "fade_gray": "fadegrays",
    "fadefast": "fadefast",
    "fadeslow": "fadeslow",

    # Zoom, Squeeze & Glitch
    "zoomin": "zoomin",
    "zoomout": "zoomin",
    "squeezeh": "squeezeh",
    "squeezev": "squeezev",
    "pixelize": "pixelize",
    "hblur": "hblur",
    "radial": "radial",

    # Whip & Wind Motion Blurs
    "hlwind": "hlwind",
    "hrwind": "hrwind",
    "vuwind": "vuwind",
    "vdwind": "vdwind",

    # Slides & Smooth Motion
    "slide_left": "slideleft",
    "slide_right": "slideright",
    "slide_up": "slideup",
    "slide_down": "slidedown",
    "smooth_left": "smoothleft",
    "smooth_right": "smoothright",
    "smooth_up": "smoothup",
    "smooth_down": "smoothdown",

    # Cover & Reveal
    "cover_left": "coverleft",
    "cover_right": "coverright",
    "cover_up": "coverup",
    "cover_down": "coverdown",
    "reveal_left": "revealleft",
    "reveal_right": "revealright",
    "reveal_up": "revealup",
    "reveal_down": "revealdown",

    # Wipes
    "wipe_left": "wipeleft",
    "wipe_right": "wiperight",
    "wipe_up": "wipeup",
    "wipe_down": "wipedown",
    "wipe_tl": "wipetl",
    "wipe_tr": "wipetr",
    "wipe_bl": "wipebl",
    "wipe_br": "wipebr",

    # Iris & Shutters
    "circleopen": "circleopen",
    "circleclose": "circleclose",
    "circle_crop": "circlecrop",
    "rect_crop": "rectcrop",
    "vertopen": "vertopen",
    "vertclose": "vertclose",
    "horzopen": "horzopen",
    "horzclose": "horzclose",

    # Slice Cutaways
    "hlslice": "hlslice",
    "hrslice": "hrslice",
    "vuslice": "vuslice",
    "vdslice": "vdslice",

    # Diagonals
    "diag_tl": "diagtl",
    "diag_tr": "diagtr",
    "diag_bl": "diagbl",
    "diag_br": "diagbr",
}

COLOR_FILTER_GRAPHS = {
    "cinematic": "eq=contrast=1.22:saturation=1.05,colorchannelmixer=rr=1.08:bb=0.92",
    "cyberpunk": "colorchannelmixer=rr=1.15:gg=0.85:bb=1.2,eq=contrast=1.1",
    "vintage": ("colorchannelmixer=rr=.393:rg=.769:rb=.189"
                ":gr=.349:gg=.686:gb=.168:br=.272:bg=.534:bb=.131"),
    "vibrant": "eq=contrast=1.18:saturation=1.35",
    "monochrome": "hue=s=0",
}

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):([\d.]+)")
_VIDEO_DIMS_RE = re.compile(r"Video:.*?\D(\d{2,5})x(\d{2,5})")
_OUT_TIME_RE = re.compile(r"out_time=(\d+):(\d+):([\d.]+)")


def ffmpeg_exe() -> str:
    """Resolve the ffmpeg binary: PATH first, then the imageio-ffmpeg bundle."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe_media(path: str) -> Dict[str, Any]:
    """Read duration, video dimensions, and stream presence via ffmpeg -i."""
    if not os.path.exists(path):
        raise FileNotFoundError(f"Media file not found: {path}")
    proc = subprocess.run(
        [ffmpeg_exe(), "-hide_banner", "-i", path],
        capture_output=True, text=True, errors="replace",
    )
    info = proc.stderr or ""
    duration = 0.0
    m = _DURATION_RE.search(info)
    if m:
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    dims = _VIDEO_DIMS_RE.search(info)
    return {
        "duration": duration,
        "width": int(dims.group(1)) if dims else None,
        "height": int(dims.group(2)) if dims else None,
        "has_video": "Video:" in info,
        "has_audio": "Audio:" in info,
    }


def extract_audio(video_path: str, output_audio_path: str) -> Dict[str, Any]:
    """Extract the audio track of a video to MP3."""
    info = probe_media(video_path)
    if not info["has_audio"]:
        raise ValueError("The uploaded video file does not contain an audio track.")

    os.makedirs(os.path.dirname(output_audio_path) or ".", exist_ok=True)
    proc = subprocess.run(
        [ffmpeg_exe(), "-y", "-i", video_path, "-vn",
         "-c:a", "libmp3lame", "-q:a", "2", output_audio_path],
        capture_output=True, text=True, errors="replace",
    )
    if proc.returncode != 0 or not os.path.exists(output_audio_path):
        raise RuntimeError(f"Audio extraction failed: {(proc.stderr or '')[-500:]}")
    return {
        "success": True,
        "output_path": output_audio_path,
        "filename": os.path.basename(output_audio_path),
        "duration": round(info["duration"], 2),
    }


def _fmt(value: float) -> str:
    return f"{value:.4f}"


def _quote_expr(expr: str) -> str:
    """Quote a per-frame expression for use inside a filter graph."""
    return "'" + expr.replace(",", "\\,") + "'"


def _pulse_expr(beat_times: Sequence[float], amp: float, decay: float,
                oscillate: float = 0.0) -> str:
    """Sum of exponentially-decaying pulses fired at each beat time."""
    terms = []
    for b in beat_times:
        term = f"gte(t,{_fmt(b)})*exp(-{decay}*(t-{_fmt(b)}))"
        if oscillate:
            term += f"*sin({oscillate}*(t-{_fmt(b)}))"
        terms.append(term)
    return f"{amp}*({'+'.join(terms)})" if terms else "0"


def _effect_beats(beats: Sequence[float], limit: int = 150) -> List[float]:
    """Interior beats to fire effects on, evenly thinned past the cap."""
    interior = list(beats[1:-1])
    if len(interior) <= limit:
        return interior
    step = len(interior) / limit
    return [interior[int(i * step)] for i in range(limit)]


def _beat_effect_graph(effect: str, beats: Sequence[float],
                       width: int, height: int) -> Optional[str]:
    """Filter fragment applying flash/zoom/shake pulses on the beat hits."""
    hits = _effect_beats(beats)
    if effect == "none" or not hits:
        return None

    flash = f"eq=brightness={_quote_expr(_pulse_expr(hits, 0.32, 18))}:eval=frame"

    # Zoom: scale w/h support per-frame 't' with eval=frame (crop w/h do not);
    # dimensions are forced even for yuv420p, then a center-crop restores the
    # canvas so the pulse reads as a punch-in.
    zoom_factor = f"(1+0.10*({_pulse_expr(hits, 1.0, 12)}))"
    zoom = (
        f"scale=w={_quote_expr(f'2*trunc(iw*{zoom_factor}/2)')}"
        f":h={_quote_expr(f'2*trunc(ih*{zoom_factor}/2)')}:eval=frame,"
        f"crop={width}:{height}"
    )

    # Shake: crop x/y ARE per-frame expressions; crop size stays static & even.
    shake_x = _quote_expr(f"(iw-ow)/2+iw*0.02*({_pulse_expr(hits, 1.0, 20, 55)})")
    shake_y = _quote_expr(f"(ih-oh)/2+ih*0.02*({_pulse_expr(hits, 1.0, 20, 47)})")
    shake = (f"crop=w='2*trunc(iw*0.47)':h='2*trunc(ih*0.47)'"
             f":x={shake_x}:y={shake_y},scale={width}:{height}")

    if effect == "flash":
        return flash
    if effect == "zoom":
        return zoom
    if effect == "shake":
        return shake
    if effect == "mixed":
        soft_flash = (f"eq=brightness={_quote_expr(_pulse_expr(hits, 0.22, 18))}"
                      f":eval=frame")
        return f"{zoom},{soft_flash}"
    return None


def _input_args(segments) -> List[str]:
    args: List[str] = []
    for seg, path in segments:
        if seg.loop:
            # Source is shorter than the needed length: loop it at input level.
            args += ["-stream_loop", "-1", "-t", _fmt(seg.src_length + 0.5), "-i", path]
        else:
            args += ["-ss", _fmt(seg.src_start), "-t", _fmt(seg.src_length + 0.5),
                     "-i", path]
    return args


def _segment_chain(seg, k: int, width: int, height: int, fps: int,
                   bg_mode: str = "none", bg_color: str = "#0f172a",
                   chroma_color: str = "#00FF00", bg_image_path: Optional[str] = None) -> str:
    """Filter subgraph for segment k: scale/crop, speed ramp, background removal/keying, trim."""
    base_chain = (
        f"[{k}:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1"
    )
    if seg.ramp and seg.src_length > seg.length + 0.01:
        fast_src = 2 * (seg.src_length - seg.length)
        remap = f"if(lt(T,{_fmt(fast_src)}),T/2,T-{_fmt(fast_src / 2)})/TB"
        base_chain += f",setpts={_quote_expr(remap)}"

    clean_bg = (bg_color or "#0f172a").replace("#", "0x")
    clean_chroma = (chroma_color or "#00FF00").replace("#", "0x")

    if bg_image_path and os.path.exists(bg_image_path):
        bg_gen = f"movie='{bg_image_path}',scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,fps={fps}[bgc{k}]"
    else:
        bg_gen = f"color=c={clean_bg}:s={width}x{height}:r={fps}[bgc{k}]"

    if bg_mode in ("chromakey", "green_screen", "blue_screen"):
        ck_color = "0x0000FF" if bg_mode == "blue_screen" or "blue" in clean_chroma.lower() else clean_chroma
        lines = [
            f"{base_chain},chromakey=color={ck_color}:similarity=0.28:blend=0.12[fg{k}]",
            bg_gen,
            f"[bgc{k}][fg{k}]overlay=format=auto,trim=duration={_fmt(seg.length)},setpts=PTS-STARTPTS,fps={fps},settb=AVTB,format=yuv420p[v{k}]"
        ]
        return ";\n".join(lines)
    elif bg_mode == "blur_bg":
        lines = [
            f"{base_chain},split[rawfg{k}][rawbg{k}]",
            f"[rawbg{k}]boxblur=25:25[blur{k}]",
            f"[rawfg{k}]chromakey=color={clean_chroma}:similarity=0.28:blend=0.12[fg{k}]",
            f"[blur{k}][fg{k}]overlay=format=auto,trim=duration={_fmt(seg.length)},setpts=PTS-STARTPTS,fps={fps},settb=AVTB,format=yuv420p[v{k}]"
        ]
        return ";\n".join(lines)

    return f"{base_chain},trim=duration={_fmt(seg.length)},setpts=PTS-STARTPTS,fps={fps},settb=AVTB,format=yuv420p[v{k}]"


VALID_XFADE_SET = {
    "fade", "wipeleft", "wiperight", "wipeup", "wipedown", "slideleft",
    "slideright", "slideup", "slidedown", "circlecrop", "rectcrop", "distance",
    "fadeblack", "fadewhite", "radial", "smoothleft", "smoothright", "smoothup",
    "smoothdown", "circleopen", "circleclose", "vertopen", "vertclose",
    "horzopen", "horzclose", "dissolve", "pixelize", "diagtl", "diagtr",
    "diagbl", "diagbr", "hlslice", "hrslice", "vuslice", "vdslice", "hblur",
    "fadegrays", "wipetl", "wipetr", "wipebl", "wipebr", "squeezeh", "squeezev",
    "zoomin", "fadefast", "fadeslow", "hlwind", "hrwind", "vuwind", "vdwind",
    "coverleft", "coverright", "coverup", "coverdown", "revealleft",
    "revealright", "revealup", "revealdown",
}


def _build_filter_graph(plan, width: int, height: int, fps: int,
                        color_filter: str, beat_effect: str,
                        audio_input_index: int,
                        text_overlay: Optional[Dict[str, Any]] = None,
                        audio_volume: float = 1.0,
                        audio_fade_in: float = 0.0,
                        audio_fade_out: float = 0.8,
                        bg_mode: str = "none",
                        bg_color: str = "#0f172a",
                        chroma_color: str = "#00FF00",
                        bg_target: str = "master_only",
                        bg_image_path: Optional[str] = None) -> str:
    """Compose the full filter graph: normalize inputs, xfade chain, beat
    effects, color grade, text overlay, audio filters."""
    lines: List[str] = []
    n = len(plan.segments)

    for k, seg in enumerate(plan.segments):
        apply_bg = (bg_mode != "none")
        if apply_bg:
            target_source = plan.sync_source if plan.sync_source is not None else 0
            if bg_target == "master_only":
                apply_bg = (seg.source == target_source)
            elif bg_target == "broll_only":
                apply_bg = (seg.source != target_source)

        mode = bg_mode if apply_bg else "none"
        lines.append(_segment_chain(seg, k, width, height, fps, mode, bg_color, chroma_color))

    if n == 1:
        last_label = "v0"
    elif plan.transition_duration <= 0:
        inputs = "".join(f"[v{k}]" for k in range(n))
        lines.append(f"{inputs}concat=n={n}:v=1:a=0[vcat]")
        last_label = "vcat"
    else:
        prev = "v0"
        for j in range(1, n):
            seg = plan.segments[j]
            raw_trans = seg.transition or "crossfade"
            transition = XFADE_TRANSITIONS.get(raw_trans, "fade")
            if transition not in VALID_XFADE_SET:
                transition = "fade"
            out = f"x{j}" if j < n - 1 else "xlast"
            lines.append(
                f"[{prev}][v{j}]xfade=transition={transition}"
                f":duration={_fmt(plan.transition_duration)}"
                f":offset={_fmt(seg.out_start)}[{out}]"
            )
            prev = out
        last_label = prev

    finishing = []
    effect_graph = _beat_effect_graph(beat_effect, plan.beats, width, height)
    if effect_graph:
        finishing.append(effect_graph)
    color_graph = COLOR_FILTER_GRAPHS.get(color_filter)
    if color_graph:
        finishing.append(color_graph)

    # Text / Title overlay filter
    if text_overlay and isinstance(text_overlay, dict) and text_overlay.get("text"):
        text_str = str(text_overlay.get("text", "")).replace(":", "\\:").replace("'", "'\\''")
        pos = text_overlay.get("position", "bottom")
        size = int(text_overlay.get("font_size", 42))
        color = text_overlay.get("color", "white")

        if pos == "top":
            y_expr = "50"
        elif pos == "center":
            y_expr = "(h-text_h)/2"
        else:
            y_expr = "h-text_h-60"

        drawtext = f"drawtext=text='{text_str}':x=(w-text_w)/2:y={y_expr}:fontsize={size}:fontcolor={color}:box=1:boxcolor=black@0.4:boxborderw=8"
        finishing.append(drawtext)

    finishing.append("format=yuv420p")
    lines.append(f"[{last_label}]{','.join(finishing)}[vout]")

    total = plan.total_duration
    audio_chain = [f"atrim=duration={_fmt(total)}", "asetpts=PTS-STARTPTS"]
    if audio_volume != 1.0:
        audio_chain.append(f"volume={audio_volume:g}")
    if audio_fade_in > 0:
        audio_chain.append(f"afade=t=in:st=0:d={audio_fade_in:g}")

    fade_out_d = audio_fade_out if audio_fade_out > 0 else 0.8
    fade_start = max(0.0, total - fade_out_d)
    audio_chain.append(f"afade=t=out:st={_fmt(fade_start)}:d={fade_out_d:g}")

    lines.append(f"[{audio_input_index}:a]{','.join(audio_chain)}[aout]")
    return ";\n".join(lines)


_TIME_RE = re.compile(r"out_time=(\d+):(\d+):([\d.]+)")


def _run_with_progress(cmd: List[str], total_duration: float,
                       progress_callback: ProgressCallback) -> None:
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, errors="replace",
    )
    stderr_chunks: List[str] = []

    def _drain_stderr():
        for line in proc.stderr:
            stderr_chunks.append(line)

    drain = threading.Thread(target=_drain_stderr, daemon=True)
    drain.start()

    for line in proc.stdout:
        line_str = line.strip()
        if line_str.startswith("out_time="):
            m = _TIME_RE.match(line_str)
            if m and total_duration > 0 and progress_callback:
                done = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                pct = 10.0 + min(1.0, done / total_duration) * 85.0
                progress_callback(pct, f"Encoding video... {done:.1f}s / {total_duration:.1f}s")

    proc.stdout.close()
    proc.wait()
    drain.join(timeout=5)
    if proc.returncode != 0:
        tail = "".join(stderr_chunks)[-800:]
        raise RuntimeError(f"ffmpeg render failed (exit {proc.returncode}): {tail}")


def _hex_to_bgr(hex_str: str) -> tuple:
    hex_str = (hex_str or "#0f172a").lstrip("#")
    if len(hex_str) == 6:
        r = int(hex_str[0:2], 16)
        g = int(hex_str[2:4], 16)
        b = int(hex_str[4:6], 16)
        return (b, g, r)
    return (42, 23, 15)


def render_ffmpeg(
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
    """Render the beat-synced montage with a single ffmpeg pass."""
    bg_image_path = str(UPLOAD_DIR / bg_image_filename) if bg_image_filename else None
    if progress_callback:
        progress_callback(3.0, "Probing media files...")

    source_infos = [probe_media(vp) for vp in video_paths]
    usable = [(orig, vp, info) for orig, (vp, info)
              in enumerate(zip(video_paths, source_infos))
              if info["has_video"] and info["duration"] > 0.1]
    if not usable:
        raise ValueError("Could not load any valid video clips.")
    paths = [vp for _, vp, _ in usable]
    durations = [info["duration"] for _, _, info in usable]
    # Filtering can shift indices; remap the sync (master) source to survive it.
    sync_source = next((pos for pos, (orig, _, _) in enumerate(usable)
                        if orig == sync_source_index), None)

    audio_info = probe_media(audio_path)
    if not audio_info["has_audio"]:
        raise ValueError("Audio file has no audio stream.")

    source_windows = None
    if smart_selection:
        if progress_callback:
            progress_callback(5.0, "Scanning footage for black frames & camera shake...")
        try:
            from app.scene_analysis import good_windows
            source_windows = good_windows(paths)
        except Exception as err:
            print(f"Scene scan unavailable: {err}")

    # AI Subject Matting pre-pass for regular non-green screen footage
    if bg_mode != "none":
        if progress_callback:
            progress_callback(6.0, "Removing background with AI subject segmentation...")
        try:
            import hashlib
            from app.ai_matting import process_video_ai_matting
            bg_bgr = _hex_to_bgr(bg_color)
            bg_img_p = str(UPLOAD_DIR / bg_image_filename) if bg_image_filename else None

            matted_paths = []
            target = sync_source if sync_source is not None else 0
            for idx, vp in enumerate(paths):
                should_mat = (bg_target == "all") or (bg_target == "master_only" and idx == target) or (bg_target == "broll_only" and idx != target)
                if should_mat:
                    cache_key = hashlib.md5(f"{vp}:{bg_color}:{bg_image_filename}:{bg_mode}".encode()).hexdigest()[:10]
                    matted_p = f"{vp}.{cache_key}.aimat.mp4"
                    if not os.path.exists(matted_p):
                        if process_video_ai_matting(vp, matted_p, bg_color_bgr=bg_bgr, bg_image_path=bg_img_p):
                            matted_paths.append(matted_p)
                        else:
                            matted_paths.append(vp)
                    else:
                        matted_paths.append(matted_p)
                else:
                    matted_paths.append(vp)
            paths = matted_paths
        except Exception as err:
            print(f"AI background matting error: {err}")

    plan = plan_segments(
        beat_times, durations,
        transition_type=transition_type,
        transition_duration=transition_duration,
        randomize_clips=randomize_clips,
        seed=seed,
        segment_clips=segment_clips,
        source_windows=source_windows,
        speed_ramp=speed_ramp,
        sync_source=sync_source,
        master_weight=master_weight,
        unique_broll=unique_broll,
        clip_order=clip_order,
    )
    # Never render past the end of the audio track.
    if audio_info["duration"] > 0:
        plan.total_duration = min(plan.total_duration, audio_info["duration"])

    quality_cfg = QUALITY_PRESETS.get(quality, QUALITY_PRESETS["standard"])
    first_info = usable[0][2]
    width, height = target_size(aspect_ratio, quality,
                                (first_info["width"], first_info["height"]))

    if progress_callback:
        progress_callback(8.0, f"Planning {len(plan.segments)} beat-synced cuts...")

    seg_inputs = [(seg, paths[seg.source]) for seg in plan.segments]
    graph = _build_filter_graph(
        plan, width, height, quality_cfg["fps"], color_filter, beat_effect,
        audio_input_index=len(seg_inputs),
        text_overlay=text_overlay,
        audio_volume=audio_volume,
        audio_fade_in=audio_fade_in,
        audio_fade_out=audio_fade_out,
        bg_mode=bg_mode,
        bg_color=bg_color,
        chroma_color=chroma_color,
        bg_target=bg_target,
        bg_image_path=bg_image_path,
    )

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    # A filter graph with many segments can exceed the OS command-line limit,
    # so it is always passed via a script file.
    graph_file = tempfile.NamedTemporaryFile(
        "w", suffix=".filter", delete=False, dir=os.path.dirname(output_path) or None
    )
    try:
        graph_file.write(graph)
        graph_file.close()

        cmd = [
            ffmpeg_exe(), "-y",
            "-threads", "0",
            "-filter_complex_threads", "0",
            *_input_args(seg_inputs),
            "-i", audio_path,
            "-filter_complex_script", graph_file.name,
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264",
            "-preset", quality_cfg["preset"],
            "-crf", str(quality_cfg["crf"]),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            "-t", _fmt(plan.total_duration),
            "-progress", "pipe:1", "-nostats", "-loglevel", "error",
            output_path,
        ]
        _run_with_progress(cmd, plan.total_duration, progress_callback)
    finally:
        try:
            os.unlink(graph_file.name)
        except OSError:
            pass

    if progress_callback:
        progress_callback(100.0, "Video rendering complete!")

    return {
        "success": True,
        "engine": "ffmpeg",
        "output_path": output_path,
        "filename": os.path.basename(output_path),
        "duration": round(plan.total_duration, 2),
        "segment_count": len(plan.segments),
        "seed": plan.seed,
        "resolution": f"{width}x{height}",
    }
