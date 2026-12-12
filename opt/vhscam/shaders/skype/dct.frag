// The forward DCT of each 8x8 block, quantised. Each texel holds one
// coefficient of its block: the block's corner plus (u, v). The steps
// are the JPEG tables scaled by the IJG quality rule, the quality
// following the bandwidth.

uniform sampler2D picture;  // YCbCr
uniform sampler2D clock;

out vec4 coefficient;

const float QUALITY_GOOD = 45.0;  // JPEG quality on a good line, 1 to 100
const float QUALITY_BAD = 3.0;    // and on a bad one

const float LUMA[64] = float[64](
    16.0, 11.0, 10.0, 16.0, 24.0, 40.0, 51.0, 61.0,
    12.0, 12.0, 14.0, 19.0, 26.0, 58.0, 60.0, 55.0,
    14.0, 13.0, 16.0, 24.0, 40.0, 57.0, 69.0, 56.0,
    14.0, 17.0, 22.0, 29.0, 51.0, 87.0, 80.0, 62.0,
    18.0, 22.0, 37.0, 56.0, 68.0, 109.0, 103.0, 77.0,
    24.0, 35.0, 55.0, 64.0, 81.0, 104.0, 113.0, 92.0,
    49.0, 64.0, 78.0, 87.0, 103.0, 121.0, 120.0, 101.0,
    72.0, 92.0, 95.0, 98.0, 112.0, 100.0, 103.0, 99.0);

const float CHROMA[64] = float[64](
    17.0, 18.0, 24.0, 47.0, 99.0, 99.0, 99.0, 99.0,
    18.0, 21.0, 26.0, 66.0, 99.0, 99.0, 99.0, 99.0,
    24.0, 26.0, 56.0, 99.0, 99.0, 99.0, 99.0, 99.0,
    47.0, 66.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0,
    99.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0,
    99.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0,
    99.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0,
    99.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0);


void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    ivec2 corner = p / 8 * 8;
    ivec2 k = p - corner;

    float cx[8], cy[8];
    for (int i = 0; i < 8; i++) {
        cx[i] = cos(float(2 * i + 1) * float(k.x) * PI / 16.0);
        cy[i] = cos(float(2 * i + 1) * float(k.y) * PI / 16.0);
    }
    vec3 sum = vec3(0.0);
    for (int y = 0; y < 8; y++) {
        for (int x = 0; x < 8; x++) {
            vec3 f = texelFetch(picture, corner + ivec2(x, y), 0).rgb;
            f = f * 255.0 - vec3(128.0, 0.0, 0.0);
            sum += f * (cx[x] * cy[y]);
        }
    }
    float ax = k.x == 0 ? 0.70710678 : 1.0;
    float ay = k.y == 0 ? 0.70710678 : 1.0;
    sum *= 0.25 * ax * ay;

    float q = texelFetch(clock, ivec2(0), 0).x;
    float quality = mix(QUALITY_BAD, QUALITY_GOOD, q);
    float scale = quality < 50.0 ? 5000.0 / quality : 200.0 - 2.0 * quality;
    int i = k.y * 8 + k.x;
    float sy = max(floor((LUMA[i] * scale + 50.0) / 100.0), 1.0);
    float sc = max(floor((CHROMA[i] * scale + 50.0) / 100.0), 1.0);
    vec3 s = vec3(sy, sc, sc);
    coefficient = vec4(round(sum / s) * s, 1.0);
}
