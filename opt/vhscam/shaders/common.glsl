// Shared by every pass. Pictures are stored with their first row at
// texture row 0, so gl_FragCoord.y counts lines from the top.

uniform uint frame;      // frame counter, seeds the noise
uniform float time;      // seconds since start
uniform vec2 sig_size;   // samples per line, lines per frame

const float PI = 3.14159265358979;

uint pcg(uint v) {
    uint state = v * 747796405u + 2891336453u;
    uint word = ((state >> ((state >> 28u) + 4u)) ^ state) * 277803737u;
    return (word >> 22u) ^ word;
}

// Uniform in [0, 1).
float rand(uint a, uint b, uint c) {
    return float(pcg(a ^ pcg(b ^ pcg(c)))) * (1.0 / 4294967296.0);
}

float rand(int a, int b, uint c) {
    return rand(uint(a), uint(b), c);
}

// Smooth value noise in [-1, 1] along one axis.
float noise1(float x, uint seed) {
    float i = floor(x);
    float f = x - i;
    f = f * f * (3.0 - 2.0 * f);
    float a = rand(uint(int(i)), seed, 0x9e37u);
    float b = rand(uint(int(i) + 1), seed, 0x9e37u);
    return mix(a, b, f) * 2.0 - 1.0;
}

float fbm(float x, uint seed, int octaves) {
    float sum = 0.0;
    float amp = 0.5;
    for (int o = 0; o < octaves; o++) {
        sum += amp * noise1(x, seed + uint(o) * 0x51edu);
        x *= 2.0;
        amp *= 0.5;
    }
    return sum;
}

// NTSC colour: the subcarrier runs a quarter turn per sample, and its
// phase flips on every line and every frame, which is what makes the
// dots crawl.
float subcarrier(int x, int line) {
    return 0.5 * PI * float(x) + PI * float((line + int(frame)) & 1);
}

vec3 rgb_to_yiq(vec3 c) {
    return vec3(
        dot(c, vec3(0.299, 0.587, 0.114)),
        dot(c, vec3(0.5959, -0.2746, -0.3213)),
        dot(c, vec3(0.2115, -0.5227, 0.3112))
    );
}

vec3 yiq_to_rgb(vec3 c) {
    return vec3(
        dot(c, vec3(1.0, 0.956, 0.619)),
        dot(c, vec3(1.0, -0.272, -0.647)),
        dot(c, vec3(1.0, -1.106, 1.703))
    );
}

// Tape static as luma.
float tape_static(vec2 px) {
    int line = int(px.y);
    uint seed = pcg(uint(line) ^ (frame * 0x2c1bu));
    // Grain stretched along the line, each line a little brighter or
    // darker than the next, and a dark band rolling up through it.
    float grain = noise1(px.x * 0.7, seed) * 0.32
        + (rand(line, int(frame), 0x77u) - 0.5) * 0.16
        + (rand(uint(px.x), seed, 0x13u) - 0.5) * 0.25;
    float band = fract(time * 0.08) * 1.5 - 0.25;
    float dark = exp(-pow((px.y / sig_size.y - band) / 0.08, 2.0));
    return 0.42 + grain - 0.15 * dark;
}
