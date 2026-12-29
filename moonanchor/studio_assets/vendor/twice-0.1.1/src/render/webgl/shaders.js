/**
 * GLSL ES 3.00 sources. The mesh fragment shader always emits premultiplied
 * color; straight textures are used as-is for the tint mix and premultiplied at
 * the end, PMA textures are un-premultiplied for the two-color mix. This
 * matches the CPU reference rasterizer.
 */
export const MESH_VERTEX_SHADER = `#version 300 es
in vec2 a_position;
in vec2 a_uv;
in vec4 a_color;
in vec4 a_dark;
uniform vec4 u_projection;
out vec2 v_uv;
out vec4 v_color;
out vec4 v_dark;
void main() {
  vec2 clip = a_position * u_projection.xy + u_projection.zw;
  gl_Position = vec4(clip, 0.0, 1.0);
  v_uv = a_uv;
  v_color = a_color;
  v_dark = a_dark;
}
`;

export const MESH_FRAGMENT_SHADER = `#version 300 es
precision mediump float;
uniform sampler2D u_texture;
uniform bool u_pma;
in vec2 v_uv;
in vec4 v_color;
in vec4 v_dark;
out vec4 outColor;
void main() {
  vec4 tex = texture(u_texture, v_uv);
  vec3 straight = u_pma ? (tex.a > 0.00001 ? tex.rgb / tex.a : vec3(0.0)) : tex.rgb;
  vec3 rgb = mix(v_dark.rgb, v_color.rgb, straight);
  float alpha = tex.a * v_color.a;
  outColor = vec4(rgb * alpha, alpha);
}
`;

export const CLIP_VERTEX_SHADER = `#version 300 es
in vec2 a_position;
uniform vec4 u_projection;
void main() {
  vec2 clip = a_position * u_projection.xy + u_projection.zw;
  gl_Position = vec4(clip, 0.0, 1.0);
}
`;

export const CLIP_FRAGMENT_SHADER = `#version 300 es
precision mediump float;
out vec4 outColor;
void main() {
  outColor = vec4(0.0);
}
`;