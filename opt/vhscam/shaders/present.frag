// The screen: back to RGB at the output size, with faint gaps between
// the lines and the corners a touch darker.

uniform sampler2D tape;
uniform vec2 out_size;
uniform float scanlines;   // how dark the gaps between lines are
uniform float vignette;

out vec4 color;

void main() {
    vec2 uv = gl_FragCoord.xy / out_size;
    vec3 rgb = yiq_to_rgb(texture(tape, uv).rgb);

    // One field's worth of lines: half the lines in the signal.
    float line = uv.y * sig_size.y * 0.5;
    float d = abs(fract(line) - 0.5) * 2.0;
    rgb *= 1.0 - scanlines * d * d;

    vec2 c = uv - 0.5;
    rgb *= 1.0 - vignette * dot(c, c) * 2.0;

    color = vec4(clamp(rgb, 0.0, 1.0), 1.0);
}
