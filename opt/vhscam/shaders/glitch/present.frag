// The screen: the working picture blown up to the output size with
// nearest-neighbour, so the blocks stay hard, the chroma at half
// resolution both ways like 4:2:0 video, back to RGB.

uniform sampler2D picture;

out vec4 color;

void main() {
    ivec2 px = ivec2(gl_FragCoord.xy / out_size * sig_size);
    float y = texelFetch(picture, px, 0).x;
    ivec2 c = px & ~1;
    vec2 cc = 0.25 * (texelFetch(picture, c, 0).yz
        + texelFetch(picture, c + ivec2(1, 0), 0).yz
        + texelFetch(picture, c + ivec2(0, 1), 0).yz
        + texelFetch(picture, c + ivec2(1, 1), 0).yz);
    vec3 rgb = vec3(
        y + 1.403 * cc.y,
        y - 0.344 * cc.x - 0.714 * cc.y,
        y + 1.773 * cc.x
    );
    color = vec4(clamp(rgb, 0.0, 1.0), 1.0);
}
