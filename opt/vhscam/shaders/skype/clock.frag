// The connection, one pixel kept from frame to frame. The bandwidth
// wanders by itself, and some stretches of time it collapses and comes
// back. Frames go out at a rate the bandwidth allows, a little
// unevenly, and some stretches nothing gets through at all.
//
// x: quality, 0 for none to 1 for a good line
// y: when the next frame goes out, seconds
// z: 1 if a frame goes out now
// w: 1 while the picture is frozen

uniform sampler2D last_clock;

out vec4 clock;

const float WANDER = 0.1;          // how fast the bandwidth drifts, a second
const float CRASH_CHANCE = 0.15;   // of each CRASH_LENGTH stretch collapsing
const float CRASH_LENGTH = 3.0;    // seconds
const float FREEZE_CHANCE = 0.07;  // of each FREEZE_LENGTH stretch stopping
const float FREEZE_LENGTH = 1.5;   // seconds
const float FPS_GOOD = 15.0;       // frames a second on a good line
const float FPS_BAD = 2.0;         // and on a bad one

void main() {
    vec4 c = fresh ? vec4(0.0) : texelFetch(last_clock, ivec2(0), 0);

    float q = 0.6 + 0.8 * fbm(time * WANDER, 0x5c1u, 3);
    float span = time / CRASH_LENGTH;
    if (rand(int(floor(span)), 0, 0xc4a5u) < CRASH_CHANCE) {
        q *= 1.0 - 0.95 * sin(3.14159 * fract(span));
    }
    q = clamp(q, 0.0, 1.0);

    bool frozen = rand(int(floor(time / FREEZE_LENGTH)), 1, 0xf2eeu)
        < FREEZE_CHANCE;

    float next = c.y;
    float go = 0.0;
    if (fresh || (time >= next && !frozen)) {
        go = 1.0;
        float fps = mix(FPS_BAD, FPS_GOOD, q * q);
        next = time + (0.7 + 0.6 * rand(frame, 2u, 0x3a7u)) / fps;
    }
    clock = vec4(q, next, go, frozen ? 1.0 : 0.0);
}
