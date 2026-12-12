// The webcam: the middle 4:3 of the camera's picture, as YCbCr, with
// the colour shared by each 2x2 pixels as the codec keeps it. When the
// line is bad the picture is sent at half the size. A cheap sensor's
// noise rides on top, worst in the dark.

uniform sampler2D camera;   // BGR, as the camera sends it
uniform sampler2D clock;

out vec4 ycc;

const float HALF_SIZE_BELOW = 0.3;  // quality under which the size halves
const float NOISE = 0.035;          // the sensor's noise in the dark

vec3 at(vec2 px, float scale) {
    // The 4:3 middle of a 16:9 picture, in the camera's coordinates.
    vec2 uv = px / target_size;
    float wide = (out_size.y * 4.0 / 3.0) / out_size.x;
    uv.x = 0.5 + (uv.x - 0.5) * wide;
    // A few taps over the pixel's footprint.
    vec2 d = scale / target_size * vec2(wide, 1.0) * 0.25;
    vec3 sum = texture(camera, uv + vec2(-d.x, -d.y)).bgr
        + texture(camera, uv + vec2(d.x, -d.y)).bgr
        + texture(camera, uv + vec2(-d.x, d.y)).bgr
        + texture(camera, uv + vec2(d.x, d.y)).bgr;
    return sum * 0.25;
}

void main() {
    float q = texelFetch(clock, ivec2(0), 0).x;
    float scale = q < HALF_SIZE_BELOW ? 2.0 : 1.0;
    vec2 px = (floor(gl_FragCoord.xy / scale) + 0.5) * scale;
    vec2 pair = (floor(gl_FragCoord.xy / (2.0 * scale)) + 0.5) * 2.0 * scale;

    vec3 rgb = at(px, scale);
    float y = dot(rgb, vec3(0.299, 0.587, 0.114));
    float grain = rand(uint(px.x) + uint(px.y) * 4096u, frame, 0x9a1u) - 0.5;
    y += grain * NOISE * (1.5 - y);

    vec3 c = at(pair, 2.0 * scale);
    float cy = dot(c, vec3(0.299, 0.587, 0.114));
    ycc = vec4(y, (c.b - cy) * 0.564, (c.r - cy) * 0.713, 1.0);
}
