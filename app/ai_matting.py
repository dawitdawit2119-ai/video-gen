"""Fast AI Background Removal and Matting using MediaPipe SelfieSegmenter (50+ FPS)."""
import os
import cv2
import numpy as np
from pathlib import Path
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision

MODEL_PATH = Path(__file__).parent / "selfie_segmenter.tflite"
_segmenter = None


def get_segmenter():
    global _segmenter
    if _segmenter is None:
        if not MODEL_PATH.exists():
            import urllib.request
            url = "https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_segmenter/float16/latest/selfie_segmenter.tflite"
            urllib.request.urlretrieve(url, str(MODEL_PATH))
        base_options = python.BaseOptions(model_asset_path=str(MODEL_PATH))
        options = vision.ImageSegmenterOptions(
            base_options=base_options, output_category_mask=True
        )
        _segmenter = vision.ImageSegmenter.create_from_options(options)
    return _segmenter


def process_video_ai_matting(input_video_path: str, output_video_path: str,
                              chroma_bg_bgr=(0, 255, 0)) -> bool:
    """Process a video file with AI selfie segmentation, replacing background with keyable solid green color."""
    try:
        segmenter = get_segmenter()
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

            # Fast 256x256 inference
            small = cv2.resize(frame, (256, 256))
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            res = segmenter.segment(mp_image)
            mask_small = res.category_mask.numpy_view()

            # Upscale mask back to original frame size & smooth edges
            mask = cv2.resize(mask_small, (width, height), interpolation=cv2.INTER_LINEAR)
            alpha = (mask > 0).astype(float)
            alpha = cv2.GaussianBlur(alpha, (9, 9), 0)
            alpha = np.expand_dims(alpha, axis=-1)

            composite = (frame.astype(float) * alpha + bg_canvas.astype(float) * (1.0 - alpha)).astype(np.uint8)
            out.write(composite)

        cap.release()
        out.release()
        return os.path.exists(output_video_path) and os.path.getsize(output_video_path) > 0
    except Exception as err:
        print(f"AI matting failed for {input_video_path}: {err}")
        return False
