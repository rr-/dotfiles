// Motion, as a video codec would see it: for each block of the picture,
// how far it moved since the last frame, found by trying offsets and
// keeping the one that matches best, and how much it has been moving
// lately. Works on the picture before the static, so the noise does not
// read as motion.

uniform sampler2D current;      // this frame's picture before the static
uniform sampler2D previous;     // the last frame's
uniform sampler2D last_motion;  // this pass's own output, a frame ago

out vec4 motion;

const int BLOCK = 16;           // samples on a block's side
const int REACH = 12;           // samples a block is searched across
const int STRIDE = 2;           // samples between offsets tried
const float SETTLE = 0.9;       // how much of the movement is kept a frame

float luma(sampler2D t, ivec2 p) {
    return texelFetch(t, clamp(p, ivec2(0), ivec2(sig_size) - 1), 0).r;
}

// How badly the block matches the last frame shifted by d, on a sparse
// grid of its samples.
float mismatch(ivec2 origin, ivec2 d) {
    float sum = 0.0;
    for (int gy = 0; gy < BLOCK; gy += 4) {
        for (int gx = 0; gx < BLOCK; gx += 4) {
            ivec2 p = origin + ivec2(gx, gy);
            sum += abs(luma(current, p) - luma(previous, p - d));
        }
    }
    return sum / 16.0;
}

void main() {
    ivec2 origin = ivec2(gl_FragCoord.xy) * BLOCK;
    float still = mismatch(origin, ivec2(0));
    vec2 moved = vec2(0.0);
    // Flat or unchanged blocks match anything; leave them be.
    if (still > 0.02) {
        float best = still * 0.8;
        for (int dy = -REACH; dy <= REACH; dy += STRIDE) {
            for (int dx = -REACH; dx <= REACH; dx += STRIDE) {
                float m = mismatch(origin, ivec2(dx, dy));
                if (m < best) {
                    best = m;
                    moved = vec2(dx, dy);
                }
            }
        }
    }
    float before = frame == 0u
        ? 0.0 : texelFetch(last_motion, ivec2(gl_FragCoord.xy), 0).b;
    float energy = max(before * SETTLE, smoothstep(1.0, 6.0, length(moved)));
    motion = vec4(moved, energy, 1.0);
}
