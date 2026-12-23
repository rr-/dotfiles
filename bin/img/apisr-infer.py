import os
import sys
import time

import cv2
import numpy as np
import torch

sys.path.append(os.path.abspath("."))
from test_code.test_utils import load_grl, load_rrdb

BG = (230, 238, 243)  # BGR of #f3eee6
TILE, PAD = 512, 32


def ramp(n, scale):
    """Weights that rise from the tile's edges over its padding."""
    i = torch.arange(n)
    return torch.clamp(
        torch.minimum(i + 1, n - i).float() / (PAD * scale), max=1
    )


def tiled(g, t, scale):
    """Run the model in overlapping tiles, feathered together, so a picture
    of any size fits on the card."""
    _, _, h, w = t.shape
    out = torch.zeros(3, h * scale, w * scale)
    weight = torch.zeros(1, h * scale, w * scale)
    step = TILE - 2 * PAD
    for y in range(0, max(h - 2 * PAD, 1), step):
        for x in range(0, max(w - 2 * PAD, 1), step):
            y0, x0 = min(y, max(h - TILE, 0)), min(x, max(w - TILE, 0))
            y1, x1 = min(y0 + TILE, h), min(x0 + TILE, w)
            # the model wants sides divisible by 4
            th, tw = (y1 - y0) // 4 * 4, (x1 - x0) // 4 * 4
            y1, x1 = y0 + th, x0 + tw
            with torch.no_grad():
                o = g(t[:, :, y0:y1, x0:x1].cuda())[0].cpu()
            m = (
                ramp(th * scale, scale)[:, None]
                * ramp(tw * scale, scale)[None, :]
            )
            out[:, y0 * scale : y1 * scale, x0 * scale : x1 * scale] += o * m
            weight[:, y0 * scale : y1 * scale, x0 * scale : x1 * scale] += m
    return out / weight.clamp(min=1e-6)


def run(inp, out, model, scale, pre):
    rgba = cv2.imread(inp, cv2.IMREAD_UNCHANGED)
    if rgba.ndim == 2:
        rgba = cv2.cvtColor(rgba, cv2.COLOR_GRAY2BGRA)
    elif rgba.shape[2] == 3:
        rgba = cv2.cvtColor(rgba, cv2.COLOR_BGR2BGRA)
    a = rgba[:, :, 3:4].astype(np.float32) / 255
    bgr = (
        (rgba[:, :, :3] * a + np.array(BG, np.float32) * (1 - a))
        .round()
        .astype(np.uint8)
    )
    alpha = rgba[:, :, 3]
    if pre != 1:
        sz = (int(bgr.shape[1] * pre), int(bgr.shape[0] * pre))
        bgr = cv2.resize(bgr, sz, interpolation=cv2.INTER_AREA)
        alpha = cv2.resize(alpha, sz, interpolation=cv2.INTER_AREA)
    h, w = bgr.shape[:2]
    bgr = bgr[: h // 4 * 4, : w // 4 * 4]
    alpha = alpha[: h // 4 * 4, : w // 4 * 4]
    if model == "GRL":
        g = load_grl("pretrained/4x_APISR_GRL_GAN_generator.pth", scale=4)
    else:
        g = load_rrdb("pretrained/2x_APISR_RRDB_GAN_generator.pth", scale=2)
    t = (
        torch.from_numpy(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        .permute(2, 0, 1)[None]
        .float()
        .div(255)
    )
    t0 = time.time()
    o = tiled(g, t, scale)
    torch.cuda.synchronize()
    dt = time.time() - t0
    o = (o.clamp(0, 1).permute(1, 2, 0).numpy() * 255).round().astype(np.uint8)
    o = cv2.cvtColor(o, cv2.COLOR_RGB2BGR)
    al = cv2.resize(
        alpha, (o.shape[1], o.shape[0]), interpolation=cv2.INTER_LANCZOS4
    )
    cv2.imwrite(out, np.dstack([o, al]))
    print(
        out,
        o.shape,
        "%.1fs" % dt,
        "peak %.1fGB" % (torch.cuda.max_memory_allocated() / 1e9),
        flush=True,
    )


if __name__ == "__main__":
    inp, out, model, scale, pre = sys.argv[1:6]
    run(inp, out, model, int(scale), float(pre))
