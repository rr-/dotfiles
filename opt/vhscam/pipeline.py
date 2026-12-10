"""A chain of full-screen fragment shader passes on a headless GL context.

Shared by the effects: compiles the passes, recompiles them when a
shader file changes, and uploads camera frames.
"""

import sys
from pathlib import Path

import moderngl
import numpy as np

SHADERS = Path(__file__).resolve().parent / "shaders"


def create_context() -> moderngl.Context:
    try:
        return moderngl.create_standalone_context(backend="egl", require=330)
    except Exception:
        return moderngl.create_standalone_context(require=330)


class ShaderPipeline:
    """Passes named after the .frag files in a directory under shaders/.

    Every pass gets shaders/common.glsl ahead of its own source and runs
    on one triangle that covers its target.
    """

    def __init__(self, passes: tuple[str, ...], directory: Path = SHADERS):
        self.ctx = create_context()
        self.directory = directory
        self.pass_names = passes
        self.passes: dict[str, moderngl.Program] = {}
        self.vaos: dict[str, moderngl.VertexArray] = {}
        self.shader_stamp = self._shader_stamp()
        self.shader_check = 0.0
        self._load_shaders()
        self.camera: moderngl.Texture | None = None

    def target(
        self,
        size: tuple[int, int],
        components: int,
        dtype: str,
        linear: bool = True,
    ) -> tuple[moderngl.Texture, moderngl.Framebuffer]:
        """A texture to render into, and its framebuffer."""
        tex = self.ctx.texture(size, components, dtype=dtype)
        tex.repeat_x = tex.repeat_y = False
        f = moderngl.LINEAR if linear else moderngl.NEAREST
        tex.filter = (f, f)
        return tex, self.ctx.framebuffer(color_attachments=[tex])

    def _shader_stamp(self) -> tuple[tuple[str, int], ...]:
        return tuple(
            (str(path), path.stat().st_mtime_ns)
            for path in sorted(SHADERS.rglob("*"))
            if path.is_file()
        )

    def _load_shaders(self) -> None:
        """Compile every pass; raises and keeps the old ones on an error."""
        ctx = self.ctx
        vert = (SHADERS / "quad.vert").read_text()
        common = (SHADERS / "common.glsl").read_text()
        passes = {}
        try:
            for name in self.pass_names:
                frag = (self.directory / f"{name}.frag").read_text()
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

    def reload_shaders(self, t: float) -> None:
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

    def set(self, name: str, **values) -> None:
        """Set a pass's uniforms, skipping those it does not use."""
        prog = self.passes[name]
        # Uniforms a shader does not use are compiled away.
        for key, value in values.items():
            if key in prog:
                prog[key].value = value

    def upload_camera(self, frame_bgr: np.ndarray) -> None:
        h, w = frame_bgr.shape[:2]
        if self.camera is None or self.camera.size != (w, h):
            if self.camera is not None:
                self.camera.release()
            self.camera = self.ctx.texture((w, h), 3, alignment=1)
            self.camera.repeat_x = self.camera.repeat_y = False
        self.camera.write(np.ascontiguousarray(frame_bgr))

    def draw(self, name: str, fb: moderngl.Framebuffer) -> None:
        fb.use()
        self.vaos[name].render(moderngl.TRIANGLES, vertices=3)

    def read(self, fb: moderngl.Framebuffer, size: tuple[int, int]):
        """An RGB8 framebuffer's picture as an array."""
        w, h = size
        data = fb.read(components=3, alignment=1)
        return np.frombuffer(data, np.uint8).reshape(h, w, 3)
