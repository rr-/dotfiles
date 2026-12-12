// The stream's clock, one pixel kept from frame to frame: when the next
// keyframe is due, how many there have been, and whether this frame is
// one. Keyframes come at random intervals.

uniform sampler2D last_clock;

out vec4 clock;

const float KEYFRAME_MIN = 2.0;  // seconds
const float KEYFRAME_MAX = 8.0;

void main() {
    vec4 c = fresh ? vec4(0.0) : texelFetch(last_clock, ivec2(0), 0);
    float due = c.x;
    float count = c.y;
    float key = 0.0;
    if (fresh || time >= due) {
        key = 1.0;
        count += 1.0;
        due = time + mix(KEYFRAME_MIN, KEYFRAME_MAX,
                         rand(uint(count), 0u, 0x6b0u));
    }
    clock = vec4(due, count, key, 1.0);
}
