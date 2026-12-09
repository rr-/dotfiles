"""Tell the person in front of the camera from the background."""

import sys
import urllib.request
from pathlib import Path

import cv2
import numpy as np

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/image_segmenter/"
    "selfie_segmenter_landscape/float16/latest/"
    "selfie_segmenter_landscape.tflite"
)
MODEL_PATH = Path.home() / ".cache" / "vhscam" / MODEL_URL.rsplit("/", 1)[1]

# The model works at 256x144; this is plenty and keeps it cheap.
SIZE = (320, 180)


class Segmenter:
    """Tell the person from the background, steadied over time."""

    def __init__(self) -> None:
        from mediapipe.tasks.python import BaseOptions, vision

        if not MODEL_PATH.exists():
            MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
            print(f"vhscam: downloading {MODEL_URL}", file=sys.stderr)
            tmp = MODEL_PATH.with_suffix(".part")
            urllib.request.urlretrieve(MODEL_URL, tmp)
            tmp.rename(MODEL_PATH)
        options = vision.ImageSegmenterOptions(
            base_options=BaseOptions(model_asset_path=str(MODEL_PATH)),
            running_mode=vision.RunningMode.VIDEO,
            output_confidence_masks=True,
            output_category_mask=False,
        )
        self._segmenter = vision.ImageSegmenter.create_from_options(options)
        self._previous: np.ndarray | None = None
        self._last_ms = -1

    def __call__(self, rgb: np.ndarray, t: float) -> np.ndarray:
        import mediapipe as mp

        # Timestamps must strictly increase.
        ms = max(int(t * 1000), self._last_ms + 1)
        self._last_ms = ms
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        result = self._segmenter.segment_for_video(image, ms)
        mask = result.confidence_masks[0].numpy_view().astype(np.float32)
        if mask.ndim == 3:
            mask = mask[..., 0]
        # Blend with the last frame so the edge does not shimmer.
        if self._previous is not None:
            mask = 0.55 * mask + 0.45 * self._previous
        self._previous = mask
        mask = cv2.GaussianBlur(mask, (0, 0), 2.0)
        return np.clip((mask - 0.25) / 0.5, 0.0, 1.0)
