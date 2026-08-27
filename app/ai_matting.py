"""High-Precision AI Video Background Removal & Matting using Rembg (ONNX Runtime)."""
import os
import cv2
import numpy as np
from pathlib import Path
from typing import Optional, Tuple
from rembg import remove, new_session

_rembg_session = None

def get_rembg_session():
    global _rembg_session
    if _rembg_session is None:
        _rembg_session = new_session("u2net")
    return _rembg_session


def _prepare_bg_canvas(target_width: int, target_height: int,
                        bg_color_bgr: Tuple[int, int, int] = (42, 23, 15),
                        bg_image_path: Optional[str] = None) -> np.ndarray:
    """Prepare a background canvas matching video frame dimensions (solid color or cropped image)."""
    if bg_image_path and os.path.exists(bg_image_path):
        bg_img = cv2.imread(bg_image_path)
        if bg_img is not None and bg_img.size > 0:
            h, w = bg_img.shape[:2]
            target_ratio = target_width / target_height
            img_ratio = w / h

            if img_ratio > target_ratio:
                # Image is wider: crop sides
                new_w = int(h * target_ratio)
                start_x = (w - new_w) // 2
                cropped = bg_img[:, start_x:start_x + new_w]
            else:
                # Image is taller: crop top/bottom
                new_h = int(w / target_ratio)
                start_y = (h - new_h) // 2
                cropped = bg_img[start_y:start_y + new_h, :]

            return cv2.resize(cropped, (target_width, target_height), interpolation=cv2.INTER_CUBIC)

    return np.full((target_height, target_width, 3), bg_color_bgr, dtype=np.uint8)


def process_video_ai_matting(input_video_path: str, output_video_path: str,
                              bg_color_bgr: Tuple[int, int, int] = (42, 23, 15),
                              bg_image_path: Optional[str] = None) -> bool:
    """Process video file with Rembg AI background matting, replacing background with custom image or studio fill."""
    try:
        session = get_rembg_session()
        cap = cv2.VideoCapture(input_video_path)
        if not cap.isOpened():
            return False

        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        fourcc = cv2.VideoWriter_fourcc(*"mp4v")

        out = cv2.VideoWriter(output_video_path, fourcc, fps, (width, height))
        bg_canvas = _prepare_bg_canvas(width, height, bg_color_bgr, bg_image_path)

        # Aspect-ratio preserving inference resolution
        target_size = 512
        if width >= height:
            inf_w = target_size
            inf_h = max(64, int(target_size * height / width))
        else:
            inf_h = target_size
            inf_w = max(64, int(target_size * width / height))

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            small = cv2.resize(frame, (inf_w, inf_h), interpolation=cv2.INTER_AREA)
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            rgba_small = remove(rgb, session=session)

            alpha_small = rgba_small[:, :, 3].astype(float) / 255.0

            # Scale alpha back to native frame size
            alpha_full = cv2.resize(alpha_small, (width, height), interpolation=cv2.INTER_CUBIC)

            # High-precision subject protection: boost subject opacity (prevents clipping arms/hair/shoulders)
            alpha_protected = np.clip(alpha_full * 1.3, 0.0, 1.0)
            alpha_smooth = cv2.GaussianBlur(alpha_protected, (5, 5), 0)
            alpha = np.expand_dims(alpha_smooth, axis=-1)

            composite = (frame.astype(float) * alpha + bg_canvas.astype(float) * (1.0 - alpha)).astype(np.uint8)
            out.write(composite)

        cap.release()
        out.release()
        return os.path.exists(output_video_path) and os.path.getsize(output_video_path) > 0
    except Exception as err:
        print(f"Rembg AI matting failed for {input_video_path}: {err}")
        return False
