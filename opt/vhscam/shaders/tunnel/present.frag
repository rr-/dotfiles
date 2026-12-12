// The loop on screen, the corners a touch darker.

uniform sampler2D loop;

out vec4 color;

const float VIGNETTE = 0.35;

void main() {
    vec2 uv = gl_FragCoord.xy / out_size;
    vec3 rgb = texture(loop, uv).rgb;
    vec2 c = uv - 0.5;
    rgb *= 1.0 - VIGNETTE * dot(c, c) * 2.0;
    color = vec4(rgb, 1.0);
}
