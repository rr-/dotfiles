// Datamosh: the picture as a codec that lost its keyframes would show
// it. Where blocks have been moving, the last frame's picture is dragged
// along their motion instead of being replaced, so a moving hand pushes
// the old image around in blocky smears. Once the movement settles the
// real picture comes back.

uniform sampler2D picture;    // this frame, static and all
uniform sampler2D last_mosh;  // this pass's own output, a frame ago
uniform sampler2D motion;     // per block: movement and how lately

out vec4 result;

const float MOSH = 0.95;      // how much of the dragged picture is kept

void main() {
    vec2 px = gl_FragCoord.xy;
    vec3 now = texelFetch(picture, ivec2(px), 0).rgb;
    vec4 m = texture(motion, px / sig_size);
    vec3 dragged = frame == 0u
        ? now : texture(last_mosh, (px - m.xy) / sig_size).rgb;
    result = vec4(mix(now, dragged, MOSH * m.z), 1.0);
}
