// What the other side shows: the blocks that were sent this frame, and
// the rest left as they were, however long ago that was.

uniform sampler2D decoded;
uniform sampler2D shown;
uniform sampler2D sent;
uniform sampler2D clock;

out vec4 ycc;

void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    bool go = texelFetch(clock, ivec2(0), 0).z > 0.5
        && texelFetch(sent, p / 16, 0).r > 0.5;
    ycc = fresh || go ? texelFetch(decoded, p, 0)
                      : texelFetch(shown, p, 0);
}
