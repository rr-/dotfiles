"""The VHS effect's knobs, set from the command line and handed to its
shaders as uniforms."""

from dataclasses import dataclass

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
