// The inverse DCT: each pixel rebuilt from its block's quantised
// coefficients, with all the blocking and ringing they bring.

uniform sampler2D coefficients;

out vec4 ycc;


void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    ivec2 corner = p / 8 * 8;
    ivec2 at = p - corner;

    float cx[8], cy[8];
    for (int k = 0; k < 8; k++) {
        float a = k == 0 ? 0.70710678 : 1.0;
        cx[k] = a * cos(float(2 * at.x + 1) * float(k) * PI / 16.0);
        cy[k] = a * cos(float(2 * at.y + 1) * float(k) * PI / 16.0);
    }
    vec3 sum = vec3(0.0);
    for (int v = 0; v < 8; v++) {
        for (int u = 0; u < 8; u++) {
            vec3 c = texelFetch(coefficients, corner + ivec2(u, v), 0).rgb;
            sum += c * (cx[u] * cy[v]);
        }
    }
    sum *= 0.25;
    ycc = vec4((sum + vec3(128.0, 0.0, 0.0)) / 255.0, 1.0);
}
