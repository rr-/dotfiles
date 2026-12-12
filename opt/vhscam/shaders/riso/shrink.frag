// The camera's picture at the print's intake resolution, cropped into
// the middle by ZOOM: each pixel the average of the camera's pixels
// under it, sixteen taps on a 4 x 4 grid spread over its footprint.

uniform sampler2D camera;   // BGR, as the camera sends it

out vec4 picture;           // BGR still, as print.frag reads it

const float ZOOM = 1.5;     // into the middle of the camera's picture

void main() {
    vec2 step = 1.0 / sig_size / 4.0 / ZOOM;
    vec2 uv = (gl_FragCoord.xy - 0.5) / sig_size;
    vec2 corner = (uv - 0.5) / ZOOM + 0.5 + step * 0.5;
    vec3 sum = vec3(0.0);
    for (int y = 0; y < 4; y++) {
        for (int x = 0; x < 4; x++) {
            sum += texture(camera, corner + vec2(x, y) * step).rgb;
        }
    }
    picture = vec4(sum / 16.0, 1.0);
}
