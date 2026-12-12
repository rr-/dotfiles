#!/usr/bin/env -S uv run --script
#
# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#     "glcontext==3.2.0",
#     "mediapipe==1.3.0",
#     "moderngl==5.13.0",
#     "numpy==2.5.5",
#     "opencv-contrib-python==5.1.0.95",
#     "pillow==13.0.0",
#     "pyvirtualcam==0.15.0",
# ]
#
# [tool.uv]
# exclude-newer = "2026-12-09T00:00:00Z"
# ///
"""Feed a webcam through a VHS camcorder look into a v4l2loopback device.

The person stays in front; static covers the background. The picture
runs through a simulated composite signal and a worn tape deck on the
GPU: colour bleeds and lags, the lines wobble with the tracking and the
head switch tears the bottom. On top sit a white frame, a blinking REC
dot and the date and time.

With --effect glitch the webcam becomes a broken digital video stream
instead: datamoshed, with frozen and garbled macroblocks. With
--effect riso it becomes a risograph print, in three inks out of
register.
"""

import argparse
import datetime as dt
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path

import cv2
import numpy as np
from look import Look
from osd import Overlay
from pipeline import Pipeline, effects
from segment import SIZE as MASK_SIZE
from segment import Segmenter

RECORD_SECONDS = 10


def resolve_input(spec: str) -> str:
    """Return a device path for a path or part of a camera's name."""
    if spec.startswith("/dev/"):
        return spec
    for node in sorted(Path("/sys/class/video4linux").glob("video*")):
        name = (node / "name").read_text().strip()
        index = (node / "index").read_text().strip()
        if spec.lower() in name.lower() and index == "0":
            return f"/dev/{node.name}"
    sys.exit(f"vhscam: no camera whose name contains {spec!r}")


def open_camera(
    path: str, size: tuple[int, int], fps: int
) -> cv2.VideoCapture:
    cap = cv2.VideoCapture(path, cv2.CAP_V4L2)
    if not cap.isOpened():
        sys.exit(f"vhscam: cannot open {path}")
    # Most webcams only reach 720p30 over USB 2 when sending MJPEG.
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
    cap.set(cv2.CAP_PROP_FPS, fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


class Feed:
    """Uploads the person's mask and the on-screen display, when the
    effect reads them."""

    def __init__(
        self,
        effect: Pipeline,
        size: tuple[int, int],
        tape: str,
        mirror: bool,
        no_static: bool,
    ):
        self.effect = effect
        self.no_static = no_static
        self.segmenter: Segmenter | None = None
        self.overlay = Overlay(size, label=tape.upper())
        self.overlay.mirror = mirror

    def __call__(self, frame_bgr: np.ndarray, t: float) -> None:
        effect = self.effect
        if effect.uses("mask"):
            if self.no_static:
                if "mask" not in effect.external:
                    ones = np.ones(MASK_SIZE[::-1], np.float32)
                    effect.upload("mask", ones, "f4")
            else:
                if self.segmenter is None:
                    self.segmenter = Segmenter()
                small = cv2.resize(
                    frame_bgr, MASK_SIZE, interpolation=cv2.INTER_AREA
                )
                rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                effect.upload("mask", self.segmenter(rgb, t), "f4")
        if effect.uses("osd"):
            image = self.overlay.image(
                dt.datetime.now(), force="osd" not in effect.external
            )
            if image is not None:
                effect.upload("osd", image)


def record(
    frames: Iterator[np.ndarray],
    path: Path,
    size: tuple[int, int],
    fps: int,
) -> None:
    """Encode RECORD_SECONDS of frames to an H.264 file through ffmpeg."""
    w, h = size
    ffmpeg = subprocess.Popen(
        [
            "ffmpeg",
            "-loglevel", "error",
            "-y",
            "-f", "rawvideo",
            "-pix_fmt", "rgb24",
            "-s", f"{w}x{h}",
            "-r", str(fps),
            "-i", "-",
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",
            # Plays in browsers and chat apps, and starts before it is
            # all downloaded.
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(path),
        ],
        stdin=subprocess.PIPE,
    )  # fmt: skip
    assert ffmpeg.stdin is not None
    print(f"vhscam: recording {RECORD_SECONDS} s to {path}", file=sys.stderr)
    try:
        for _, out in zip(range(RECORD_SECONDS * fps), frames):
            ffmpeg.stdin.write(out.tobytes())
    finally:
        ffmpeg.stdin.close()
        if ffmpeg.wait() != 0:
            sys.exit(f"vhscam: ffmpeg failed writing {path}")
    print(f"vhscam: wrote {path}", file=sys.stderr)


def parse_size(text: str) -> tuple[int, int]:
    w, h = text.lower().split("x")
    return int(w), int(h)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "-i",
        "--input",
        default="C920",
        help="camera device path or part of its name (default: C920)",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="v4l2loopback device (default: the first one found)",
    )
    parser.add_argument("-s", "--size", type=parse_size, default=(1280, 720))
    parser.add_argument(
        "--effect",
        choices=effects(),
        default="vhs",
        help="vhs: a worn VHS camcorder; glitch: a broken digital video "
        "stream; riso: a risograph print; any directory under shaders/ "
        "with a pipeline.toml (default: vhs)",
    )
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument(
        "-k",
        "--strength",
        type=float,
        default=1.0,
        help="how worn the tape is: 0.5 subtle, 1 default, 2 trashed",
    )
    parser.add_argument(
        "--saturation",
        type=float,
        default=1.4,
        help="colour saturation, 1 leaves it as the camera sees it (default: 1.4)",
    )
    parser.add_argument(
        "--tape",
        choices=("sp", "lp", "ep"),
        default="sp",
        help="tape speed: the longer the play time, the softer (default: sp)",
    )
    parser.add_argument(
        "--mirror",
        action="store_true",
        help="draw the date and REC back to front, so they read the right "
        "way round in a meeting app's mirrored self-view (others then see "
        "them flipped)",
    )
    parser.add_argument(
        "--static-opacity",
        type=float,
        default=0.5,
        help="how much static covers the background, 0 to 1 (default: 0.5)",
    )
    parser.add_argument(
        "--no-static",
        action="store_true",
        help="keep the real background instead of static",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="show the result in a window instead of a virtual camera",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        metavar="PNG",
        help="write one processed frame to a file and exit",
    )
    parser.add_argument(
        "--record",
        type=Path,
        metavar="MP4",
        help=f"record {RECORD_SECONDS} seconds to an H.264 file and exit",
    )
    args = parser.parse_args()

    device = resolve_input(args.input)
    cap = open_camera(device, args.size, args.fps)
    look = Look.make(
        args.strength, args.saturation, args.tape, args.static_opacity
    )
    effect = Pipeline(args.effect, args.size, uniforms=asdict(look))
    feed = Feed(effect, args.size, args.tape, args.mirror, args.no_static)
    start = time.monotonic()

    def frames():
        while True:
            ok, frame = cap.read()
            if not ok:
                sys.exit(f"vhscam: lost {device}")
            t = time.monotonic() - start
            feed(frame, t)
            yield effect(frame, t)

    if args.snapshot:
        # Let the exposure and the mask settle first.
        for _, out in zip(range(45), frames()):
            pass
        cv2.imwrite(str(args.snapshot), cv2.cvtColor(out, cv2.COLOR_RGB2BGR))
        return

    if args.record:
        record(frames(), args.record, args.size, args.fps)
        return

    if args.preview:
        for out in frames():
            cv2.imshow("vhscam", cv2.cvtColor(out, cv2.COLOR_RGB2BGR))
            if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                return

    import pyvirtualcam

    w, h = args.size
    with pyvirtualcam.Camera(w, h, args.fps, device=args.output) as cam:
        print(
            f"vhscam: {device} -> {cam.device}, Ctrl-C to stop",
            file=sys.stderr,
        )
        try:
            for out in frames():
                cam.send(out)
                cam.sleep_until_next_frame()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
