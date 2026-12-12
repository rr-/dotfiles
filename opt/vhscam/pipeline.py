"""Effects as chains of full-screen fragment shader passes.

Each effect is a directory under shaders/ holding its passes' .frag
files and a pipeline.toml that names its textures and its passes, in the
order they run, with what each pass reads and writes. Every pass gets
shaders/common.glsl ahead of its own source.

A texture can keep its last few versions: with history = N, "name@k"
reads it as it was k frames ago, for k below N, so feedback is a pass
that reads "name@1" and writes "name". Plain "name" reads the latest
version, this frame's if a pass has written it yet. Strictly the history
counts writes, not frames, which is the same for a texture written once
a frame; a pass with repeat = N runs N times in a row, so a pass that
reads and writes the same texture, with history = 2, iterates on it.

For longer memories a texture can instead have depth = N and from =
"other": after each pass that writes "other", the engine copies it into
the next of N tiles of one big texture. A pass reading it gets a vec4
uniform named after its sampler with "_ring" on the end, and finds a
frame in it with ring_frame and ring_sample from common.glsl.

The external textures "camera", "mask" and "osd" are whatever the
caller uploads. Every pass gets the caller's uniforms, the pipeline's
[uniforms], and frame, time, sig_size (the "signal" size), out_size,
target_size (the size of what the pass writes) and fresh, which is true
on a frame where kept textures have no history yet.

Editing any file under shaders/ while it runs reloads the effect: the
passes are compiled again, textures whose description changed are made
anew, empty, and the others keep their contents. A mistake prints and
leaves the effect running as it was.
"""

import math
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

import moderngl
import numpy as np

SHADERS = Path(__file__).resolve().parent / "shaders"

EXTERNAL = ("camera", "mask", "osd")


def effects() -> list[str]:
    """The effects there are: directories with a pipeline.toml."""
    return sorted(p.parent.name for p in SHADERS.glob("*/pipeline.toml"))


def create_context() -> moderngl.Context:
    try:
        return moderngl.create_standalone_context(backend="egl", require=330)
    except Exception:
        return moderngl.create_standalone_context(require=330)


@dataclass(frozen=True)
class TextureSpec:
    size: tuple[int, int]
    components: int
    dtype: str
    linear: bool
    history: int
    depth: int = 0  # frames kept as tiles of one texture, if not 0
    source: str = ""  # the texture they are copied from


@dataclass
class Deep:
    """Where a deep history's tiles are and how far it has filled."""

    cols: int
    rows: int
    newest: int = -1
    filled: int = 0


@dataclass(frozen=True)
class Pass:
    shader: str
    inputs: dict[str, tuple[str, int]]  # sampler: (texture, frames back)
    outputs: tuple[str, ...]
    repeat: int = 1


@dataclass(frozen=True)
class Spec:
    sizes: dict[str, tuple[int, int]]
    textures: dict[str, TextureSpec]
    passes: tuple[Pass, ...]
    uniforms: dict[str, float]
    output: str


def parse_spec(path: Path, out_size: tuple[int, int]) -> Spec:
    data = tomllib.loads(path.read_text())
    sizes: dict[str, tuple[int, int]] = {"out": out_size}
    for name, value in data.get("sizes", {}).items():
        if isinstance(value, str):
            sizes[name] = sizes[value]
        elif isinstance(value, dict):
            w, h = sizes[value["of"]]
            div = value["div"]
            sizes[name] = (w // div, h // div)
        else:
            w, h = value
            sizes[name] = (int(w), int(h))

    textures = {}
    for name, t in data["textures"].items():
        if name in EXTERNAL:
            raise ValueError(f"{name} is an external texture")
        filter_ = t.get("filter", "linear")
        if filter_ not in ("linear", "nearest"):
            raise ValueError(f"{name}: filter is linear or nearest")
        textures[name] = TextureSpec(
            size=sizes[t["size"]],
            components=t.get("components", 4),
            dtype=t.get("dtype", "f2"),
            linear=filter_ == "linear",
            history=t.get("history", 1),
            depth=t.get("depth", 0),
            source=t.get("from", ""),
        )
    for name, t in textures.items():
        if t.depth and (t.history != 1 or t.source not in textures):
            raise ValueError(f"{name}: depth needs from and no history")
        if t.depth and textures[t.source].size != t.size:
            raise ValueError(f"{name}: from {t.source} of another size")

    passes = []
    for p in data["pass"]:
        inputs = {}
        for sampler, ref in p.get("inputs", {}).items():
            name, _, back = ref.partition("@")
            k = int(back or 0)
            if name not in EXTERNAL:
                if name not in textures:
                    raise ValueError(f"{p['shader']}: no texture {name}")
                if textures[name].depth and back:
                    raise ValueError(f"{p['shader']}: {ref} is deep, no @")
                if k >= textures[name].history:
                    raise ValueError(
                        f"{p['shader']}: {ref} needs history above {k}"
                    )
            inputs[sampler] = (name, k)
        for name in p["outputs"]:
            if name not in textures:
                raise ValueError(f"{p['shader']}: no texture {name}")
            if textures[name].depth:
                raise ValueError(f"{p['shader']}: {name} is only copied to")
        sizes_out = {textures[name].size for name in p["outputs"]}
        if len(sizes_out) != 1:
            raise ValueError(f"{p['shader']}: outputs differ in size")
        passes.append(
            Pass(
                p["shader"],
                inputs,
                tuple(p["outputs"]),
                repeat=p.get("repeat", 1),
            )
        )

    output = data["output"]
    if textures[output].dtype != "f1":
        raise ValueError(f"the output {output} must be f1")
    return Spec(
        sizes=sizes,
        textures=textures,
        passes=tuple(passes),
        uniforms=data.get("uniforms", {}),
        output=output,
    )


class Pipeline:
    def __init__(
        self,
        effect: str,
        out_size: tuple[int, int],
        uniforms: dict[str, float] | None = None,
    ):
        self.ctx = create_context()
        self.directory = SHADERS / effect
        self.out_size = out_size
        self.uniforms = uniforms or {}
        self.frame = 0
        self.head: dict[str, int] = {}  # the latest version in each ring
        self.fresh = True
        self.external: dict[str, moderngl.Texture] = {}
        self.textures: dict[str, list[moderngl.Texture]] = {}
        self.specs: dict[str, TextureSpec] = {}
        self.programs: dict[str, moderngl.Program] = {}
        self.vaos: dict[str, moderngl.VertexArray] = {}
        self.fbs: dict[tuple[int, ...], moderngl.Framebuffer] = {}
        self.deep: dict[str, Deep] = {}
        vert = (SHADERS / "quad.vert").read_text()
        self.copy = self.ctx.program(
            vertex_shader=vert,
            fragment_shader="""#version 330
                uniform sampler2D source;
                uniform vec2 origin;
                out vec4 color;
                void main() {
                    color = texelFetch(
                        source, ivec2(gl_FragCoord.xy - origin), 0);
                }
            """,
        )
        self.copy_vao = self.ctx.vertex_array(self.copy, [])
        self.stamp = self._stamp()
        self.check = 0.0
        self._load()

    def uses(self, name: str) -> bool:
        """Whether a pass reads an external texture."""
        return any(
            ref == name
            for p in self.spec.passes
            for ref, _ in p.inputs.values()
        )

    def upload(self, name: str, image: np.ndarray, dtype: str = "f1") -> None:
        """Set an external texture from an H x W or H x W x C array."""
        h, w = image.shape[:2]
        components = 1 if image.ndim == 2 else image.shape[2]
        tex = self.external.get(name)
        if tex is None or tex.size != (w, h) or tex.components != components:
            if tex is not None:
                tex.release()
            tex = self.ctx.texture(
                (w, h), components, dtype=dtype, alignment=1
            )
            tex.repeat_x = tex.repeat_y = False
            self.external[name] = tex
        tex.write(np.ascontiguousarray(image))

    def _stamp(self) -> tuple[tuple[str, int], ...]:
        return tuple(
            (str(path), path.stat().st_mtime_ns)
            for path in sorted(SHADERS.rglob("*"))
            if path.is_file()
        )

    def _load(self) -> None:
        """Read the effect and compile it; raises, changing nothing, on an
        error."""
        spec = parse_spec(self.directory / "pipeline.toml", self.out_size)
        vert = (SHADERS / "quad.vert").read_text()
        common = (SHADERS / "common.glsl").read_text()
        programs = {}
        try:
            for shader in {p.shader for p in spec.passes}:
                frag = (self.directory / f"{shader}.frag").read_text()
                source = f"#version 330\n{common}\n#line 1\n{frag}"
                programs[shader] = self.ctx.program(
                    vertex_shader=vert, fragment_shader=source
                )
        except Exception:
            for prog in programs.values():
                prog.release()
            raise

        for vao in self.vaos.values():
            vao.release()
        for prog in self.programs.values():
            prog.release()
        self.programs = programs
        self.vaos = {
            name: self.ctx.vertex_array(prog, [])
            for name, prog in programs.items()
        }
        self.spec = spec

        # Keep what is unchanged, make anew what changed.
        changed = False
        for name in list(self.textures):
            if self.specs[name] != spec.textures.get(name):
                for tex in self.textures.pop(name):
                    tex.release()
                del self.specs[name]
                self.deep.pop(name, None)
        for name, t in spec.textures.items():
            if name in self.textures:
                continue
            changed = True
            size = t.size
            if t.depth:
                # Tiles in a grid about as wide as it is tall.
                w, h = t.size
                cols = math.ceil(math.sqrt(t.depth * h / w))
                rows = math.ceil(t.depth / cols)
                size = (cols * w, rows * h)
                limit = self.ctx.info["GL_MAX_TEXTURE_SIZE"]
                if max(size) > limit:
                    raise ValueError(f"{name}: {size} is over {limit}")
                self.deep[name] = Deep(cols, rows)
            ring = []
            for _ in range(t.history):
                tex = self.ctx.texture(size, t.components, dtype=t.dtype)
                tex.repeat_x = tex.repeat_y = False
                f = moderngl.LINEAR if t.linear else moderngl.NEAREST
                tex.filter = (f, f)
                ring.append(tex)
            self.textures[name] = ring
            self.specs[name] = t
            self.head[name] = -1
        if changed:
            for fb in self.fbs.values():
                fb.release()
            self.fbs = {}
            self.fresh = True

    def _reload(self, t: float) -> None:
        if t - self.check < 0.5:
            return
        self.check = t
        try:
            stamp = self._stamp()
        except OSError:
            return  # an editor swapping the file in; try next time
        if stamp == self.stamp:
            return
        self.stamp = stamp
        try:
            self._load()
        except Exception as e:
            print(f"vhscam: not reloaded: {e}", file=sys.stderr)
        else:
            print("vhscam: reloaded", file=sys.stderr)

    def _texture(self, name: str, back: int, written: set[str]):
        """A texture as it was back frames ago; 0 is the latest."""
        if name in EXTERNAL:
            return self.external[name]
        ring = self.textures[name]
        head = self.head[name]
        if back:
            # Count from this frame's version, whether written yet or not.
            now = head if name in written else head + 1
            return ring[(now - back) % len(ring)]
        return ring[head % len(ring)]

    def _store(self, name: str) -> None:
        """Copy a deep history's source into its next tile."""
        spec, deep = self.specs[name], self.deep[name]
        atlas = self.textures[name][0]
        deep.newest = (deep.newest + 1) % spec.depth
        deep.filled = min(deep.filled + 1, spec.depth)
        w, h = spec.size
        x = deep.newest % deep.cols * w
        y = deep.newest // deep.cols * h
        fb = self._framebuffer([atlas])
        fb.viewport = (x, y, w, h)
        fb.use()
        self._texture(spec.source, 0, {spec.source}).use(0)
        self.copy["source"].value = 0
        self.copy["origin"].value = (x, y)
        self.copy_vao.render(moderngl.TRIANGLES, vertices=3)

    def _framebuffer(self, textures: list) -> moderngl.Framebuffer:
        key = tuple(tex.glo for tex in textures)
        fb = self.fbs.get(key)
        if fb is None:
            fb = self.ctx.framebuffer(color_attachments=textures)
            self.fbs[key] = fb
        return fb

    def __call__(self, frame_bgr: np.ndarray, t: float) -> np.ndarray:
        self._reload(t)
        self.upload("camera", frame_bgr)
        spec = self.spec
        sig_size = spec.sizes.get("signal", self.out_size)
        base = {
            **self.uniforms,
            **spec.uniforms,
            "frame": self.frame,
            "time": t,
            "sig_size": sig_size,
            "out_size": self.out_size,
            "fresh": self.fresh,
        }
        written: set[str] = set()
        for p in spec.passes:
            prog = self.programs[p.shader]
            size = self.specs[p.outputs[0]].size
            for _ in range(p.repeat):
                values = dict(base, target_size=size)
                for unit, (sampler, (name, back)) in enumerate(
                    p.inputs.items()
                ):
                    self._texture(name, back, written).use(unit)
                    values[sampler] = unit
                    if name in self.deep:
                        d = self.deep[name]
                        values[f"{sampler}_ring"] = (
                            d.cols,
                            self.specs[name].depth,
                            max(d.newest, 0),
                            d.filled,
                        )
                # Uniforms a shader does not use are compiled away.
                for key, value in values.items():
                    if key in prog:
                        prog[key].value = value
                targets = []
                for name in p.outputs:
                    ring = self.textures[name]
                    targets.append(ring[(self.head[name] + 1) % len(ring)])
                self._framebuffer(targets).use()
                self.vaos[p.shader].render(moderngl.TRIANGLES, vertices=3)
                for name in p.outputs:
                    self.head[name] += 1
                written.update(p.outputs)
                for name, t in self.specs.items():
                    if t.depth and t.source in p.outputs:
                        self._store(name)

        out = self._texture(spec.output, 0, written)
        data = self._framebuffer([out]).read(components=3, alignment=1)
        self.frame += 1
        self.fresh = False
        w, h = self.out_size
        return np.frombuffer(data, np.uint8).reshape(h, w, 3)
