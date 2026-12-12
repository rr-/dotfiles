// The camera's picture at the working size, as YCbCr like a video codec
// keeps it: luma, then the blue and red differences around zero.

uniform sampler2D camera;   // BGR, as the camera sends it

out vec4 ycc;

void main() {
    vec3 rgb = texture(camera, gl_FragCoord.xy / sig_size).bgr;
    float y = dot(rgb, vec3(0.299, 0.587, 0.114));
    ycc = vec4(y, (rgb.b - y) * 0.564, (rgb.r - y) * 0.713, 1.0);
}
