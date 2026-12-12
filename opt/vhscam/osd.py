"""The camcorder's on-screen display."""

import datetime as dt

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT_PATH = "/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf"


class Overlay:
    """The camcorder's on-screen display: frame, REC dot, date and time."""

    WHITE = (245, 245, 240)

    def __init__(self, size: tuple[int, int], label: str = "SP"):
        self.w, self.h = size
        self.label = label
        # Drawn back to front, for a meeting app that mirrors its self-view.
        self.mirror = False
        self.s = s = self.h / 720
        self.font = ImageFont.truetype(FONT_PATH, round(40 * s))
        self.inset = round(28 * s)
        self.pad = self.inset + round(26 * s)
        self._key = None

    def render(self, now: dt.datetime, dot: bool) -> np.ndarray:
        """Draw the display as straight-alpha float RGBA."""
        s, pad = self.s, self.pad
        img = Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        white = (*self.WHITE, 255)
        shadow = (0, 0, 0, 200)

        # The white frame, inset from the edges.
        i = self.inset
        draw.rectangle(
            (i, i, self.w - i, self.h - i),
            outline=white,
            width=max(2, round(4 * s)),
        )

        def text(xy, string, anchor="la"):
            x, y = xy
            o = round(3 * s)
            draw.text(
                (x + o, y + o),
                string,
                font=self.font,
                fill=shadow,
                anchor=anchor,
            )
            draw.text(
                (x, y), string, font=self.font, fill=white, anchor=anchor
            )

        # REC with its blinking dot.
        r = round(14 * s)
        cy = pad + round(22 * s)
        if dot:
            draw.ellipse(
                (pad, cy - r, pad + 2 * r, cy + r), fill=(235, 30, 30, 255)
            )
        text((pad + 2 * r + round(14 * s), pad), "REC")
        text((self.w - pad, pad), self.label, anchor="ra")

        hour = now.hour % 12 or 12
        meridiem = "AM" if now.hour < 12 else "PM"
        clock = f"{meridiem} {hour:2d}:{now.minute:02d}:{now.second:02d}"
        date = now.strftime("%b. %d %Y").upper()
        line = round(48 * s)
        bottom = self.h - pad - line * 2
        text((self.w - pad, bottom), clock, anchor="ra")
        text((self.w - pad, bottom + line), date, anchor="ra")

        # Burnt-in text was soft on tape too.
        if self.mirror:
            img = img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        rgba = np.asarray(img).astype(np.float32) / 255
        return cv2.GaussianBlur(rgba, (0, 0), 0.9 * s)

    def _changed(self, now: dt.datetime) -> bool:
        dot = now.microsecond < 600_000
        key = (now.replace(microsecond=0), dot)
        if key == self._key:
            return False
        self._key = key
        return True

    def image(
        self, now: dt.datetime, force: bool = False
    ) -> np.ndarray | None:
        """The whole display with its frame as RGBA bytes, or None if it
        looks the same as last time and force is not set."""
        if not self._changed(now) and not force:
            return None
        dot = now.microsecond < 600_000
        rgba = self.render(now, dot)
        return (np.clip(rgba, 0, 1) * 255).astype(np.uint8)
