// The camcorder: frames the camera, burns in the on-screen display, and encodes it all as one composite
// signal, luma and the chroma subcarrier summed together.

uniform sampler2D camera;   // BGR, as the camera sends it
uniform sampler2D mask;     // 1 where the person is
uniform sampler2D osd;      // straight-alpha RGBA
uniform float tilt;         // degrees the camera leans
uniform float zoom;
uniform float saturation;
uniform float composite_noise;

// The signal, and how much of it is foreground: the person or the
// display, which the static stays off.
out vec2 composite;

void main() {
    vec2 px = gl_FragCoord.xy;
    vec2 uv = px / sig_size;

    // The camera leans a little; zoom in so the corners stay filled.
    float aspect = out_size.x / out_size.y;
    vec2 p = (uv - 0.5) * vec2(aspect, 1.0);
    float lean = radians(tilt + 0.25 * sin(time * 0.6));
    float c = cos(lean), s = sin(lean);
    p = mat2(c, s, -s, c) * p / zoom;
    vec2 cam_uv = p / vec2(aspect, 1.0) + 0.5;

    vec3 rgb = texture(camera, cam_uv).bgr;
    float person = texture(mask, cam_uv).r;

    // The display is drawn by the camcorder, so it does not lean.
    vec4 o = texture(osd, uv);
    rgb = mix(rgb, o.rgb, o.a);

    vec3 yiq = rgb_to_yiq(rgb);
    yiq.yz *= saturation;

    int x = int(px.x);
    int line = int(px.y);
    float phase = subcarrier(x, line);
    float signal = yiq.x + yiq.y * cos(phase) + yiq.z * sin(phase);
    signal += composite_noise * fbm(px.x * 0.25, pcg(uint(line)) ^ frame, 3);
    composite = vec2(signal, max(person, o.a));
}
