// Which macroblocks go out this frame: those that changed from what the
// other side shows by more than a threshold, which rises as the line
// gets worse, and of those only as many as the bandwidth carries. Now
// and then a still block is sent anyway, so stale ones heal.

uniform sampler2D decoded;  // YCbCr, what the coder has now
uniform sampler2D shown;    // YCbCr, what the other side shows
uniform sampler2D clock;

out vec4 sent;               // 1 in r if the block goes out

const float THRESHOLD_GOOD = 0.015;  // mean change in luma to send, good line
const float THRESHOLD_BAD = 0.12;    // and bad
const float SHARE_BAD = 0.25;        // of changed blocks that fit, bad line
const float HEAL = 0.03;             // chance a still block is sent anyway

void main() {
    ivec2 b = ivec2(gl_FragCoord.xy);
    float diff = 0.0;
    for (int y = 0; y < 16; y += 2) {
        for (int x = 0; x < 16; x += 2) {
            ivec2 p = b * 16 + ivec2(x, y);
            diff += abs(texelFetch(decoded, p, 0).r - texelFetch(shown, p, 0).r);
        }
    }
    diff /= 64.0;

    float q = texelFetch(clock, ivec2(0), 0).x;
    float threshold = mix(THRESHOLD_BAD, THRESHOLD_GOOD, q);
    float share = mix(SHARE_BAD, 1.0, q);
    float r = rand(b.x + b.y * 64, int(frame), 0x5e7u);
    bool go = (diff > threshold && r < share) || r < HEAL * q;
    sent = vec4(go ? 1.0 : 0.0, diff, 0.0, 1.0);
}
