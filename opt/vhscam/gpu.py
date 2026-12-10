"""The VHS look as a chain of fragment shaders, after ntsc-rs.

The picture is encoded into a composite signal at NTSC's 480 lines and
decoded again, which gives the dot crawl and the colour fringes, then
put through a model of a worn tape deck, then scaled to the output.
Only the background mask is worked out on the CPU.
"""

import datetime as dt
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import moderngl
import numpy as np
from osd import Overlay
from segment import SIZE as MASK_SIZE
from segment import Segmenter

SHADERS = Path(__file__).resolve().parent / "shaders"

# Samples per line and lines per frame of the simulated signal.
SIGNAL_SIZE = (720, 480)

# The shader passes in the order they run.
PASSES = ("encode", "decode", "motion", "mosh", "tape", "present")

# Samples on the side of a block the motion is found for; motion.frag
# has the same.
MOTION_BLOCK = 16

# How many frames back the two echoes of a moving person are, and how
# many past frames are kept for them.
ECHO_DELAYS = (4, 10)
HISTORY_FRAMES = max(ECHO_DELAYS) + 1

# Luma and chroma blur in samples for each tape speed: the longer the
# tape plays, the less of the picture it keeps.
TAPE_SPEEDS = {"sp": (1.0, 3.5), "lp": (1.5, 4.5), "ep": (2.1, 6.0)}


@dataclass
class Look:
    """Every knob of the effect; strength scales the damage."""

    saturation: float = 1.4
    tilt: float = 1.2
    zoom: float = 1.06
    composite_noise: float = 0.02
    phase_error: float = 0.0
    phase_noise: float = 0.06
    killer: float = 0.2
    static_opacity: float = 0.5
    luma_sigma: float = 1.0
    chroma_sigma: float = 3.5
    sharpen: float = 0.7
    chroma_delay: float = 3.0
    edge_wave: float = 1.6
    line_jitter: float = 0.5
    head_lines: float = 9.0
    head_shift: float = 28.0
    glitch_shift: float = 10.0
    luma_noise: float = 0.06
    chroma_loss: float = 0.003
    snow: float = 0.002
    scanlines: float = 0.18
    vignette: float = 0.25

    @classmethod
    def make(
        cls,
        strength: float,
        saturation: float,
        tape: str,
        static_opacity: float,
    ) -> "Look":
        k = strength
        luma_sigma, chroma_sigma = TAPE_SPEEDS[tape]
        base = cls()
        return cls(
            saturation=saturation,
            static_opacity=static_opacity,
            composite_noise=base.composite_noise * k,
            phase_noise=base.phase_noise * k,
            luma_sigma=luma_sigma,
            chroma_sigma=chroma_sigma,
            chroma_delay=base.chroma_delay * k,
            edge_wave=base.edge_wave * k,
            line_jitter=base.line_jitter * k,
            head_shift=base.head_shift * k,
            glitch_shift=base.glitch_shift * k,
            luma_noise=base.luma_noise * k,
            chroma_loss=base.chroma_loss * k,
            snow=base.snow * k,
        )


def create_context() -> moderngl.Context:
    try:
        return moderngl.create_standalone_context(backend="egl", require=330)
    except Exception:
        return moderngl.create_standalone_context(require=330)


class GpuVhs:
    def __init__(
        self,
        out_size: tuple[int, int],
        static: bool,
        look: Look,
        tape: str,
    ):
        self.out_size = out_size
        self.look = look
        self.ctx = ctx = create_context()
        self.segmenter = Segmenter() if static else None
        self.overlay = Overlay(out_size, label=tape.upper())
        self.frame = 0

        self.passes: dict[str, moderngl.Program] = {}
        self.vaos: dict[str, moderngl.VertexArray] = {}
        self.shader_stamp = self._shader_stamp()
        self.shader_check = 0.0
        self._load_shaders()

        def target(size, components, dtype, linear=True):
            tex = ctx.texture(size, components, dtype=dtype)
            tex.repeat_x = tex.repeat_y = False
            f = moderngl.LINEAR if linear else moderngl.NEAREST
            tex.filter = (f, f)
            return tex, ctx.framebuffer(color_attachments=[tex])

        self.composite, self.composite_fb = target(
            SIGNAL_SIZE, 2, "f4", linear=False
        )
        # The last few frames' pictures before the static, with the
        # person's mask, for the colour lag and the echoes. Each frame
        # writes the oldest one.
        self.decoded = ctx.texture(SIGNAL_SIZE, 4, dtype="f2")
        self.decoded.repeat_x = self.decoded.repeat_y = False
        self.decoded.filter = (moderngl.LINEAR, moderngl.LINEAR)
        self.history = []
        for _ in range(HISTORY_FRAMES):
            tex = ctx.texture(SIGNAL_SIZE, 4, dtype="f4")
            tex.repeat_x = tex.repeat_y = False
            tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
            self.history.append(tex)
        # The pickup tube's held charge, read from the last frame while
        # written for this one.
        self.tube = [ctx.texture(SIGNAL_SIZE, 4, dtype="f4") for _ in range(2)]
        self.decoded_fbs = {
            (h, t): ctx.framebuffer(
                color_attachments=[self.decoded, hist, tube]
            )
            for h, hist in enumerate(self.history)
            for t, tube in enumerate(self.tube)
        }
        # Motion per block and the moshed picture, each read from the
        # last frame while written for this one.
        motion_size = tuple(s // MOTION_BLOCK for s in SIGNAL_SIZE)
        self.motion = [
            target(motion_size, 4, "f4", linear=False) for _ in range(2)
        ]
        self.moshed = [target(SIGNAL_SIZE, 4, "f2") for _ in range(2)]
        self.taped, self.taped_fb = target(SIGNAL_SIZE, 4, "f2")
        self.out, self.out_fb = target(out_size, 4, "f1")

        self.camera = None
        self.mask = ctx.texture(MASK_SIZE, 1, dtype="f4")
        self.mask.repeat_x = self.mask.repeat_y = False
        self.mask.write(np.ones(MASK_SIZE[::-1], np.float32))
        self.osd = ctx.texture(out_size, 4, alignment=1)
        self.osd.repeat_x = self.osd.repeat_y = False

    def _shader_stamp(self) -> tuple[tuple[str, int], ...]:
        return tuple(
            (path.name, path.stat().st_mtime_ns)
            for path in sorted(SHADERS.iterdir())
        )

    def _load_shaders(self) -> None:
        """Compile every pass; raises and keeps the old ones on an error."""
        ctx = self.ctx
        vert = (SHADERS / "quad.vert").read_text()
        common = (SHADERS / "common.glsl").read_text()
        passes = {}
        try:
            for name in PASSES:
                frag = (SHADERS / f"{name}.frag").read_text()
                source = f"#version 330\n{common}\n#line 1\n{frag}"
                passes[name] = ctx.program(
                    vertex_shader=vert, fragment_shader=source
                )
        except Exception:
            for prog in passes.values():
                prog.release()
            raise
        for vao in self.vaos.values():
            vao.release()
        for prog in self.passes.values():
            prog.release()
        self.passes = passes
        self.vaos = {
            name: ctx.vertex_array(prog, []) for name, prog in passes.items()
        }

    def _reload_shaders(self, t: float) -> None:
        """Recompile the shaders when a file under shaders/ changes."""
        if t - self.shader_check < 0.5:
            return
        self.shader_check = t
        try:
            stamp = self._shader_stamp()
        except OSError:
            return  # an editor swapping the file in; try next time
        if stamp == self.shader_stamp:
            return
        self.shader_stamp = stamp
        try:
            self._load_shaders()
        except Exception as e:
            print(f"vhscam: shaders not reloaded: {e}", file=sys.stderr)
        else:
            print("vhscam: shaders reloaded", file=sys.stderr)

    def _set(self, prog: moderngl.Program, **values) -> None:
        # Uniforms a shader does not use are compiled away; skip those.
        for name, value in values.items():
            if name in prog:
                prog[name].value = value

    def _upload_camera(self, frame_bgr: np.ndarray) -> None:
        h, w = frame_bgr.shape[:2]
        if self.camera is None or self.camera.size != (w, h):
            if self.camera is not None:
                self.camera.release()
            self.camera = self.ctx.texture((w, h), 3, alignment=1)
            self.camera.repeat_x = self.camera.repeat_y = False
        self.camera.write(np.ascontiguousarray(frame_bgr))

    def __call__(self, frame_bgr: np.ndarray, t: float) -> np.ndarray:
        look = self.look
        self._reload_shaders(t)
        self._upload_camera(frame_bgr)
        if self.segmenter is not None:
            small = cv2.resize(
                frame_bgr, MASK_SIZE, interpolation=cv2.INTER_AREA
            )
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            self.mask.write(np.ascontiguousarray(self.segmenter(rgb, t)))
        osd = self.overlay.image(dt.datetime.now())
        if osd is not None:
            self.osd.write(osd)

        n = self.frame
        shared = dict(frame=n, time=t, sig_size=SIGNAL_SIZE)
        self.frame += 1

        encode = self.passes["encode"]
        self._set(
            encode,
            **shared,
            camera=0,
            mask=1,
            osd=2,
            aspect=self.out_size[0] / self.out_size[1],
            tilt=math.radians(look.tilt + 0.25 * math.sin(t * 0.6)),
            zoom=look.zoom,
            saturation=look.saturation,
            composite_noise=look.composite_noise,
        )
        self.camera.use(0)
        self.mask.use(1)
        self.osd.use(2)
        self._draw("encode", self.composite_fb)

        self._set(
            self.passes["decode"],
            **shared,
            composite=0,
            phase_error=look.phase_error,
            phase_noise=look.phase_noise,
            killer=look.killer,
            static_opacity=look.static_opacity,
            history=1,
            echo_near=2,
            echo_far=3,
            last_tube=4,
        )
        self.composite.use(0)
        past = [
            self.history[(n - d) % HISTORY_FRAMES] for d in (1, *ECHO_DELAYS)
        ]
        for unit, tex in enumerate(past, start=1):
            tex.use(unit)
        self.tube[(n + 1) % 2].use(4)
        self._draw("decode", self.decoded_fbs[n % HISTORY_FRAMES, n % 2])

        self._set(
            self.passes["tape"],
            **shared,
            yiq=0,
            luma_sigma=look.luma_sigma,
            chroma_sigma=look.chroma_sigma,
            sharpen=look.sharpen,
            chroma_delay=look.chroma_delay,
            edge_wave=look.edge_wave,
            line_jitter=look.line_jitter,
            head_lines=look.head_lines,
            head_shift=look.head_shift,
            glitch_shift=look.glitch_shift,
            luma_noise=look.luma_noise,
            chroma_loss=look.chroma_loss,
            snow=look.snow,
        )
        now, last = n % 2, (n + 1) % 2
        self._set(
            self.passes["motion"],
            **shared,
            current=0,
            previous=1,
            last_motion=2,
        )
        self.history[n % HISTORY_FRAMES].use(0)
        self.history[(n - 1) % HISTORY_FRAMES].use(1)
        self.motion[last][0].use(2)
        self._draw("motion", self.motion[now][1])

        self._set(
            self.passes["mosh"],
            **shared,
            picture=0,
            last_mosh=1,
            motion=2,
        )
        self.decoded.use(0)
        self.moshed[last][0].use(1)
        self.motion[now][0].use(2)
        self._draw("mosh", self.moshed[now][1])

        self.moshed[now][0].use(0)
        self._draw("tape", self.taped_fb)

        self._set(
            self.passes["present"],
            **shared,
            tape=0,
            out_size=self.out_size,
            scanlines=look.scanlines,
            vignette=look.vignette,
        )
        self.taped.use(0)
        self._draw("present", self.out_fb)

        w, h = self.out_size
        data = self.out_fb.read(components=3, alignment=1)
        return np.frombuffer(data, np.uint8).reshape(h, w, 3)

    def _draw(self, name: str, fb: moderngl.Framebuffer) -> None:
        fb.use()
        self.vaos[name].render(moderngl.TRIANGLES, vertices=3)
