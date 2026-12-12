// The broken stream. Between keyframes the picture is predicted from
// the last one: where blocks move, the old picture is dragged along with
// them instead of being replaced, and blocks that lost their updates
// hold on to whatever they last showed. Now and then a burst of errors
// hits a run of macroblocks, in the order a codec sends them, and
// garbles them one way or another. Damage sticks: a garbled block keeps
// its garbage, dragged around by the motion, until it fades or the next
// keyframe wipes the slate.

uniform sampler2D picture;     // this frame, clean
uniform sampler2D last_state;  // this pass's own output, a frame ago
uniform sampler2D motion;      // per block: movement and how lately
uniform sampler2D clock;       // keyframe due, keyframes so far, this one is

// The picture, and how stuck it is: 1 where freshly damaged.
out vec4 state;

const float MB = 16.0;            // samples on a macroblock's side
const float MOSH = 0.97;          // how much moving blocks drag the old picture
const float DROP = 0.04;          // chance a macroblock stops updating till the next keyframe
const float STUCK_FADE = 0.985;   // how much damage is left a frame later
const int BURSTS = 3;             // most error bursts in one frame
const float BURST_CHANCE = 0.05;  // chance of each burst in a frame
const float BURST_BLOCKS = 160.0; // most macroblocks one burst garbles

vec3 last_at(vec2 px) {
    return texture(last_state, px / sig_size).rgb;
}

void main() {
    vec2 px = gl_FragCoord.xy;
    vec3 now = texelFetch(picture, ivec2(px), 0).rgb;
    vec4 k = texelFetch(clock, ivec2(0), 0);
    uint gop = uint(k.y);
    if (k.z > 0.5 || fresh) {
        state = vec4(now, 0.0);
        return;
    }

    // Predict: drag the last picture along the motion, hold on where the
    // blocks have been moving, where a macroblock dropped out and where
    // the damage is still fresh.
    vec4 m = texture(motion, px / sig_size);
    vec4 dragged = texture(last_state, (px - m.xy) / sig_size);
    ivec2 mb = ivec2(px / MB);
    float dropped = rand(mb.x, mb.y, gop * 0x2c9277b5u) < DROP ? 1.0 : 0.0;
    float stuck = dragged.a * STUCK_FADE;
    float hold = max(MOSH * m.z, max(dropped, smoothstep(0.15, 0.5, stuck)));
    vec3 c = mix(now, dragged.rgb, hold);

    // Bursts of errors over runs of macroblocks.
    int cols = int(ceil(sig_size.x / MB));
    int rows = int(ceil(sig_size.y / MB));
    int index = mb.y * cols + mb.x;
    vec2 local = px - vec2(mb) * MB;
    for (int b = 0; b < BURSTS; b++) {
        uint salt = frame * 0x9e3779b9u + uint(b) * 0x85ebca6bu;
        if (rand(0, b, salt) >= BURST_CHANCE) {
            continue;
        }
        int start = int(rand(1, b, salt) * float(cols * rows));
        int len = 1 + int(pow(rand(2, b, salt), 3.0) * BURST_BLOCKS);
        if (index < start || index >= start + len) {
            continue;
        }
        int kind = int(rand(3, b, salt) * 5.0);
        if (kind == 0) {
            // Displaced: the block comes from somewhere else entirely.
            vec2 off = floor((vec2(rand(4, b, salt), rand(5, b, salt)) - 0.5)
                * vec2(16.0, 8.0)) * MB;
            c = last_at(px + off);
        } else if (kind == 1) {
            // Smeared: the top row of the burst's first macroblock row
            // stretched down the block.
            float top = floor(float(start / cols)) * MB + 0.5;
            c = last_at(vec2(px.x, top));
        } else if (kind == 2) {
            // Only the DC survived: one flat colour per block.
            c = last_at(vec2(mb) * MB + MB * 0.5);
        } else if (kind == 3) {
            // Chroma swapped and slid sideways, and turned up.
            vec3 o = last_at(px + vec2(rand(6, b, salt) * 32.0 - 16.0, 0.0));
            c = vec3(c.x, o.z * 1.8, o.y * 1.8);
        } else {
            // A stray DCT coefficient: a cosine pattern over the block.
            float u = floor(rand(7, b, salt) * 8.0);
            float v = floor(rand(8, b, salt) * 8.0);
            float basis = cos(PI * u * (local.x + 0.5) / MB)
                * cos(PI * v * (local.y + 0.5) / MB);
            c.x += basis * (rand(9, b, salt) - 0.5) * 0.9;
            c.yz += basis * (vec2(rand(10, b, salt), rand(11, b, salt)) - 0.5);
        }
        stuck = 1.0;
    }
    state = vec4(c, stuck);
}
