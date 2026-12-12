// One turn of the loop: the last frame, zoomed in about a centre that
// drifts, turned, its hue moved on and dimmed, with the person on top.

uniform sampler2D camera;   // BGR, as the camera sends it
uniform sampler2D mask;     // 1 where the person is
uniform sampler2D last;     // the loop a frame ago

out vec4 loop;

const float ZOOM = 1.035;    // how much bigger the last frame comes back
const float TURN = 0.6;      // degrees it turns each frame
const float HUE = 5.0;       // degrees its hue moves each frame
const float DECAY = 0.955;   // how much of its brightness it keeps
const float WANDER = 0.08;   // how far the centre drifts, in picture widths
const float ROOM = 0.0;      // how much of the real room shows through
const float EDGE = 0.15;     // softening of the person's outline

// Turn a colour's hue by an angle, about the grey axis, in YIQ.
vec3 hue_turn(vec3 rgb, float angle) {
    vec3 yiq = rgb_to_yiq(rgb);
    float c = cos(angle), s = sin(angle);
    yiq.yz = mat2(c, s, -s, c) * yiq.yz;
    return yiq_to_rgb(yiq);
}

void main() {
    vec2 uv = gl_FragCoord.xy / sig_size;
    float aspect = sig_size.x / sig_size.y;

    vec2 centre = vec2(0.5) + WANDER * vec2(
        sin(time * 0.21) + 0.5 * sin(time * 0.53),
        (cos(time * 0.17) + 0.5 * sin(time * 0.41)) / aspect
    );
    vec2 p = (uv - centre) * vec2(aspect, 1.0);
    float a = radians(TURN);
    p = mat2(cos(a), sin(a), -sin(a), cos(a)) * p / ZOOM;
    vec2 back = p / vec2(aspect, 1.0) + centre;

    vec3 trail = vec3(0.0);
    if (!fresh && all(greaterThanEqual(back, vec2(0.0)))
            && all(lessThanEqual(back, vec2(1.0)))) {
        trail = hue_turn(texture(last, back).rgb, radians(HUE)) * DECAY;
    }

    vec3 cam = texture(camera, uv).bgr;
    float person = smoothstep(0.5 - EDGE, 0.5 + EDGE, texture(mask, uv).r);
    vec3 behind = mix(trail, cam, ROOM);
    loop = vec4(clamp(mix(behind, cam, person), 0.0, 1.0), 1.0);
}
