// The tape: what a worn VHS deck does to a picture on the way back out.
// Lines slide sideways with the tracking, luma loses its fine detail and
// gets an edge-enhancement halo, chroma is smeared, late and blended with
// the line above, and noise and snow land on top.

uniform sampler2D yiq;
uniform float luma_sigma;      // samples; the tape speed sets this
uniform float chroma_sigma;    // samples
uniform float sharpen;         // edge enhancement, 0 for none
uniform float chroma_delay;    // samples the chroma runs late
uniform float edge_wave;       // samples of slow sideways wobble
uniform float line_jitter;     // samples of random sideways jitter
uniform float head_lines;      // lines torn by the head switch
uniform float head_shift;      // samples the last line is pushed
uniform float glitch_shift;    // samples a passing tracking glitch pushes
uniform float luma_noise;
uniform float chroma_loss;     // chance a line loses its colour
uniform float snow;            // chance of a speck per stretch of line

out vec4 result;

// How far a whole line is pushed sideways, and how hard a tracking
// glitch is hitting it.
vec2 line_offset(int line) {
    float y = float(line);
    float h = sig_size.y;
    float offset = edge_wave * fbm(y * 0.03 - time * 1.7, 0x5eedu, 3);
    offset += line_jitter * (rand(line, int(frame), 0x1u) - 0.5) * 2.0;

    // Now and then a glitch band rolls down the picture.
    float band = (fract(time / 24.0) * 4.0 - 1.0) * h;
    float glitch = exp(-pow((y - band) / (h / 60.0), 2.0));
    offset += glitch * glitch_shift
        * (0.6 + 0.8 * rand(line, int(frame), 0x2u));

    // The head switch tears the bottom lines, harder towards the end.
    float torn = clamp((y - (h - head_lines)) / head_lines, 0.0, 1.0);
    offset += torn * torn * head_shift
        * (1.0 + 0.3 * (rand(line, int(frame), 0x3u) - 0.5));
    return vec2(offset, max(glitch, torn));
}

vec3 fetch(float x, int line) {
    vec2 uv = vec2((x + 0.5) / sig_size.x, (float(line) + 0.5) / sig_size.y);
    return texture(yiq, uv).rgb;
}

// Luma soft and wide, and chroma, all filtered along one line.
void filter_line(int line, float x, out float luma, out float wide,
                 out vec2 chroma) {
    luma = 0.0;
    wide = 0.0;
    chroma = vec2(0.0);
    float wl = 0.0, ww = 0.0, wc = 0.0;
    float wide_sigma = luma_sigma * 3.0;
    for (int k = -12; k <= 12; k++) {
        float fk = float(k);
        vec3 s = fetch(x + fk, line);
        float a = exp(-fk * fk / (2.0 * luma_sigma * luma_sigma));
        float b = exp(-fk * fk / (2.0 * wide_sigma * wide_sigma));
        luma += a * s.x;
        wide += b * s.x;
        wl += a;
        ww += b;
        float c = exp(-fk * fk / (2.0 * chroma_sigma * chroma_sigma));
        chroma += c * fetch(x + fk - chroma_delay, line).yz;
        wc += c;
    }
    luma /= wl;
    wide /= ww;
    chroma /= wc;
}

// Specks of snow: each stretch of line may hold one, a bright dot that
// trails off to the right.
float snow_at(float x, int line, float chance) {
    const float stretch = 24.0;
    float total = 0.0;
    for (int j = -1; j <= 0; j++) {
        int id = int(floor(x / stretch)) + j;
        uint salt = frame * 0x9e3779b9u;
        if (rand(id, line, salt) >= chance) {
            continue;
        }
        float start = (float(id) + rand(id, line, salt ^ 0xa5u)) * stretch;
        float d = x - start;
        if (d >= 0.0) {
            float tail = 1.5 + 6.0 * rand(id, line, salt ^ 0x5au);
            total += exp(-d / tail) * (0.4 + 0.6 * rand(id, line, salt));
        }
    }
    return total;
}

void main() {
    int line = int(gl_FragCoord.y);
    vec2 shift = line_offset(line);
    float x = gl_FragCoord.x - 0.5 - shift.x;

    float luma, wide;
    vec2 chroma;
    filter_line(line, x, luma, wide, chroma);
    luma += sharpen * (luma - wide);

    // VHS blends the colour of each line with the one above.
    if (line > 0) {
        vec2 above_shift = line_offset(line - 1);
        float l2, w2;
        vec2 c2;
        filter_line(line - 1, gl_FragCoord.x - 0.5 - above_shift.x,
                    l2, w2, c2);
        chroma = 0.5 * (chroma + c2);
    }

    if (rand(line, int(frame), 0x4u) < chroma_loss) {
        chroma = vec2(0.0);
    }

    float hit = shift.y;
    luma += luma_noise * (1.0 + 4.0 * hit)
        * (rand(uint(gl_FragCoord.x), uint(line), frame) - 0.5);
    luma += snow_at(gl_FragCoord.x, line, snow + 0.3 * hit);

    result = vec4(luma, chroma, 1.0);
}
