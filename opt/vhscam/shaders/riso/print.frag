// A risograph print of the camera's picture. The picture is split into
// three translucent colour inks and a black, which takes over the grey
// part of the colours as a print shop would, each laid down as a
// halftone screen at its own angle, a little out of register with the others and drifting as the
// drum wobbles, with uneven coverage and specks where the ink missed,
// all on off-white paper.

uniform sampler2D camera;   // BGR, as the camera sends it

out vec4 color;

// What each ink lets through, multiplied over the paper.
const vec3 PINK = vec3(1.0, 0.28, 0.69);
const vec3 TEAL = vec3(0.0, 0.47, 0.75);
const vec3 YELLOW = vec3(1.0, 0.91, 0.0);
const vec3 BLACK = vec3(0.16, 0.15, 0.19);
const vec3 PAPER = vec3(0.96, 0.94, 0.89);

const float CELL = 7.0;         // pixels between halftone dots
const float CONTRAST = 1.35;
const float SATURATION = 1.8;
const float MISREGISTER = 3.0;  // pixels the layers sit apart
const float DRIFT = 2.5;        // pixels they wander
const float BLOTCH = 0.3;       // how uneven the ink coverage is
const float MISSES = 0.0004;     // share of the dots where ink missed
const float GCR = 0.45;         // how much of the grey the black prints
const float INK_CURVE = 1.4;    // above 1 lightens the mid-tones
const float INK = 0.75;         // how opaque the inks are

vec3 picture_at(vec2 px) {
    vec3 rgb = texture(camera, px / out_size).bgr;
    float y = dot(rgb, vec3(0.299, 0.587, 0.114));
    rgb = mix(vec3(y), rgb, SATURATION);
    return clamp((rgb - 0.5) * CONTRAST + 0.5, 0.0, 1.0);
}

// How much of a pixel one ink layer covers.
float layer(vec2 px, float density, float angle, uint salt) {
    float c = cos(angle), s = sin(angle);
    vec2 p = mat2(c, -s, s, c) * px / CELL;
    vec2 cell = floor(p);
    float d = length(fract(p) - 0.5) * 2.0;

    // The drum lays ink unevenly, and here and there not at all.
    density *= 1.0 - BLOTCH
        + BLOTCH * (0.5 + 0.5 * noise1(px.x * 0.013 + px.y * 0.007, salt))
        * (0.5 + 0.5 * noise1(px.y * 0.011 - px.x * 0.005, salt ^ 0x55u));
    if (rand(uint(int(cell.x)), uint(int(cell.y)), salt) < MISSES) {
        return 0.0;
    }
    float r = sqrt(clamp(density, 0.0, 1.0)) * 1.45;
    float aa = 2.0 / CELL;
    return 1.0 - smoothstep(r - aa, r + aa, d);
}

vec2 drift(float k) {
    return vec2(sin(time * 0.31 + k * 2.1), cos(time * 0.23 + k * 1.3))
        * DRIFT;
}

void main() {
    vec2 px = gl_FragCoord.xy;

    // Each ink takes the picture from where its own layer landed.
    vec2 at_pink = px + vec2(MISREGISTER, 0.0) + drift(0.0);
    vec2 at_teal = px + vec2(-MISREGISTER, MISREGISTER * 0.6) + drift(1.0);
    vec2 at_yellow = px + vec2(0.0, -MISREGISTER) + drift(2.0);

    vec2 at_black = px + drift(3.0) * 0.5;

    // Pink holds back green, teal red and yellow blue; the black prints
    // what the three have in common, and they leave it out.
    vec3 d_pink = 1.0 - picture_at(at_pink);
    vec3 d_teal = 1.0 - picture_at(at_teal);
    vec3 d_yellow = 1.0 - picture_at(at_yellow);
    vec3 d_black = 1.0 - picture_at(at_black);
    float grey = GCR * min(min(d_black.r, d_black.g), d_black.b);
    float pink = layer(at_pink, pow(max(d_pink.g - grey, 0.0), INK_CURVE),
                       radians(75.0), 0x11u);
    float teal = layer(at_teal, pow(max(d_teal.r - grey, 0.0), INK_CURVE),
                       radians(15.0), 0x22u);
    float yellow = layer(at_yellow,
                         pow(max(d_yellow.b - grey, 0.0), INK_CURVE),
                         radians(0.0), 0x33u);
    float black = layer(at_black, pow(grey, INK_CURVE), radians(45.0),
                        0x44u);

    vec3 c = PAPER * (1.0 - 0.05 * rand(uint(px.x), uint(px.y), 0x77u));
    c *= mix(vec3(1.0), PINK, pink * INK);
    c *= mix(vec3(1.0), TEAL, teal * INK);
    c *= mix(vec3(1.0), YELLOW, yellow * INK);
    c *= mix(vec3(1.0), BLACK, black * INK);
    color = vec4(c, 1.0);
}
