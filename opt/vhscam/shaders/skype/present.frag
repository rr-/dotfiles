// The call window: the 4:3 picture stretched blurry to the height of
// the screen with black either side, in the washed, greenish colour of
// a cheap webcam's auto white balance, and the signal bars in the
// corner telling the truth about the line.

uniform sampler2D shown;    // YCbCr
uniform sampler2D clock;

out vec4 color;

const float WASH = 0.18;               // how much the colour is washed out
const float LIFT = 0.06;               // how grey the blacks are
const vec3 TINT = vec3(0.96, 1.03, 0.99);
const vec3 BACKGROUND = vec3(0.0);
const vec3 BARS = vec3(0.35, 0.8, 1.0);

void main() {
    vec2 px = gl_FragCoord.xy;
    float w = out_size.y * 4.0 / 3.0;
    float left = (out_size.x - w) * 0.5;
    vec3 c = BACKGROUND;
    if (px.x >= left && px.x < left + w) {
        vec2 uv = vec2((px.x - left) / w, px.y / out_size.y);
        vec3 ycc = texture(shown, uv).rgb;
        vec3 rgb = vec3(ycc.x + 1.402 * ycc.z,
                        ycc.x - 0.344 * ycc.y - 0.714 * ycc.z,
                        ycc.x + 1.772 * ycc.y);
        float y = dot(rgb, vec3(0.299, 0.587, 0.114));
        rgb = mix(rgb, vec3(y), WASH);
        rgb = LIFT + (1.0 - LIFT) * rgb;
        c = clamp(rgb * TINT, 0.0, 1.0);
    }

    // Five bars rising left to right in the picture's lower left; the
    // picture's rows run from the top down.
    float q = texelFetch(clock, ivec2(0), 0).x;
    int lit = int(ceil(q * 5.0));
    vec2 o = vec2(left + 16.0, out_size.y - 16.0);
    for (int i = 0; i < 5; i++) {
        float x0 = o.x + float(i) * 9.0;
        float h = 6.0 + float(i) * 5.0;
        if (px.x >= x0 && px.x < x0 + 6.0 && px.y <= o.y && px.y > o.y - h) {
            c = i < lit ? BARS : vec3(0.3);
        }
    }
    color = vec4(c, 1.0);
}
