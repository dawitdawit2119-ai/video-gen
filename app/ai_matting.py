"""AI Video Background Removal & Matting using Rembg (ONNX Runtime)."""
import os
import cv2
import numpy as np
from pathlib import Path
from rembg import remove, new_session

# Set local model directory so Rembg loads offline without any network downloads
LOCAL_MODEL_DIR = Path(__file__).parent / "models"
os.environ["U2NET_HOME"] = str(LOCAL_MODEL_DIR.absolute())

_rembg_session = None


def get_rembg_session():
    global _rembg_session
    if _rembg_session is None:
        _rembg_session = new_session("u2netp")
    return _rembg_session


def process_video_ai_matting(input_video_path: str, output_video_path: str,
                              chroma_bg_bgr=(0, 255, 0)) -> bool:
    """Process a video file with Rembg AI background matting, replacing background with keyable solid green color."""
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
        bg_canvas = np.full((height, width, 3), chroma_bg_bgr, dtype=np.uint8)

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            small = cv2.resize(frame, (320, 320))
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            rgba_small = remove(rgb, session=session)

            alpha_small = rgba_small[:, :, 3]
            alpha_full = cv2.resize(alpha_small, (width, height), interpolation=cv2.INTER_LINEAR).astype(float) / 255.0
            alpha = cv2.GaussianBlur(alpha_full, (5, 5), 0)
            alpha = np.expand_dims(alpha, axis=-1)

            composite = (frame.astype(float) * alpha + bg_canvas.astype(float) * (1.0 - alpha)).astype(np.uint8)
            out.write(composite)

        cap.release()
        out.release()
        return os.path.exists(output_video_path) and os.path.getsize(output_video_path) > 0
    except Exception as err:
        print(f"Rembg AI matting failed for {input_video_path}: {err}")
        return False
