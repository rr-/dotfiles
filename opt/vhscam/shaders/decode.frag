// The TV: splits the composite signal back into luma and chroma. A notch
// over one subcarrier cycle gives luma; multiplying by the subcarrier and
// averaging over three cycles gives chroma. Neither is clean: fine luma
// detail leaks into the colour as rainbows, and chroma edges leave a dot
// pattern in the luma.

uniform sampler2D composite;
uniform float phase_error;   // radians, a steady hue shift
uniform float phase_noise;   // radians, a hue wobble per line
uniform float killer;        // chroma left under fully opaque static
uniform float static_opacity;  // how much static covers the background
uniform sampler2D history;   // the last frame's picture, before the static
uniform sampler2D echo_near;  // the picture a few frames back
uniform sampler2D echo_far;   // the picture further back
uniform sampler2D last_tube;  // the tube's held charge, a frame ago

// Colour lag: how much of the last frame's colour lingers where the
// picture moves, 0 to 1, and how many samples the trail slides each
// frame.
const float CHROMA_LAG = 0.0;
const float CHROMA_LAG_DRIFT = 1.5;

// Echoes: sharp copies of the person from a few frames back, left
// where they were and no longer are, each with its own tint (I, Q).
const float ECHO_NEAR = 0.6;
const float ECHO_FAR = 0.35;
const vec2 ECHO_NEAR_TINT = vec2(0.15, 0.12);
const vec2 ECHO_FAR_TINT = vec2(-0.15, -0.04);

// Tube lag: a camera pickup tube's target holds its charge for a while.
// Highlights above the knee leave comet tails that fade by TUBE_TAIL a
// frame, keeping their colour, boosted by TUBE_TAIL_COLOUR; the dark
// parts of the picture catch up slowly, by TUBE_DARK_LAG.
const float TUBE_KNEE = 0.55;
const float TUBE_TAIL = 0.0;
const float TUBE_TAIL_COLOUR = 1.6;
const float TUBE_DARK_LAG = 0.0;

layout(location = 0) out vec4 yiq;
layout(location = 1) out vec4 clean;
layout(location = 2) out vec4 tube;  // tail brightness, its colour, lagged luma

float sample_at(int x, int line) {
    x = clamp(x, 0, int(sig_size.x) - 1);
    return texelFetch(composite, ivec2(x, line), 0).r;
}

void main() {
    int x = int(gl_FragCoord.x);
    int line = int(gl_FragCoord.y);

    // One cycle is four samples; half weights at the ends make the
    // window span exactly one cycle, which cancels the subcarrier.
    float y = (0.5 * sample_at(x - 2, line) + sample_at(x - 1, line)
        + sample_at(x, line) + sample_at(x + 1, line)
        + 0.5 * sample_at(x + 2, line)) / 4.0;

    float wobble = phase_error
        + phase_noise * (rand(line, int(frame), 0xc0u) - 0.5);
    float i = 0.0, q = 0.0;
    for (int k = -6; k <= 6; k++) {
        float w = abs(k) == 6 ? 0.5 : 1.0;
        float phase = subcarrier(x + k, line) + wobble;
        float s = sample_at(x + k, line);
        i += w * s * cos(phase);
        q += w * s * sin(phase);
    }
    // Twelve samples' worth of weight; demodulating halves the amplitude.
    vec3 now = vec3(y, i / 6.0, q / 6.0);

    // Colour lag: the brightness is always the present, but where the
    // colour changes, the last frame's colour lingers and fades over the
    // next few, sliding a little as it goes, so anything that moves
    // drags a smear of its colour behind it. Where nothing moves the
    // frames agree and the colour stays put.
    vec2 back_uv = (gl_FragCoord.xy - vec2(CHROMA_LAG_DRIFT, 0.0))
        / sig_size;
    vec2 prev = frame == 0u ? now.yz : texture(history, back_uv).yz;
    float moved = smoothstep(0.01, 0.06, length(now.yz - prev));
    vec2 iq = mix(now.yz, prev, CHROMA_LAG * moved);
    float back = 1.0 - texelFetch(composite, ivec2(x, line), 0).g;
    clean = vec4(now.x, iq, 1.0 - back);

    // Tube lag. The tail is the highlight held from earlier frames where
    // it is brighter than the highlight now, added on top so a bright
    // thing itself stays solid; the darks are eased towards the last
    // frame's.
    vec4 held = frame == 0u
        ? vec4(0.0, 0.0, 0.0, now.x)
        : texelFetch(last_tube, ivec2(x, line), 0);
    float highlight = max(now.x - TUBE_KNEE, 0.0);
    float tail = held.x * TUBE_TAIL;
    float charge = max(highlight, tail);
    vec2 tail_colour = highlight >= tail ? iq : held.yz;
    float dark = 1.0 - smoothstep(0.1, 0.5, now.x);
    y = mix(now.x, held.w, TUBE_DARK_LAG * dark);
    tube = vec4(charge, tail_colour, y);
    float excess = max(tail - highlight, 0.0);
    y += excess;
    iq = mix(iq, tail_colour * TUBE_TAIL_COLOUR,
             smoothstep(0.0, 0.15, excess));
    // The static goes on the luma only, so the background keeps its
    // colour under it, like a weak signal. It is blended in overlay
    // mode, so the room's shapes and shading still show through the
    // grain. Only when it covers nearly everything does the colour
    // killer mute the chroma, or the static would carry the ghost of the
    // room's colours.
    float base = clamp(y, 0.0, 1.0);
    float s = clamp(tape_static(gl_FragCoord.xy), 0.0, 1.0);
    float overlay = base < 0.5
        ? 2.0 * base * s
        : 1.0 - 2.0 * (1.0 - base) * (1.0 - s);
    y = mix(y, overlay, static_opacity * back);
    float kill = back * smoothstep(0.6, 1.0, static_opacity);
    iq *= mix(1.0, killer, kill);

    // The echoes go over the static, the far one first, and only where
    // the person was then and is not now, so they trail behind a moving
    // hand and never cover it.
    vec4 far = texelFetch(echo_far, ivec2(x, line), 0);
    float w = ECHO_FAR * far.a * back;
    y = mix(y, far.x, w);
    iq = mix(iq, far.yz + ECHO_FAR_TINT, w);
    vec4 near = texelFetch(echo_near, ivec2(x, line), 0);
    w = ECHO_NEAR * near.a * back;
    y = mix(y, near.x, w);
    iq = mix(iq, near.yz + ECHO_NEAR_TINT, w);

    yiq = vec4(y, iq, 1.0);
}
