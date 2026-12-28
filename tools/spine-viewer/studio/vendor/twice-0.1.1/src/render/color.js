/** Color helpers for the render pipeline. Colors are {r,g,b,a} in 0..1. */

export const WHITE = Object.freeze({ r: 1, g: 1, b: 1, a: 1 });

export function colorToRgba(color, fallback = WHITE) {
  if (!color || ![color.r, color.g, color.b, color.a].every((value) => Number.isFinite(value))) {
    return { r: fallback.r, g: fallback.g, b: fallback.b, a: fallback.a };
  }
  return { r: color.r, g: color.g, b: color.b, a: color.a };
}

export function multiplyRgba(a, b) {
  return { r: a.r * b.r, g: a.g * b.g, b: a.b * b.b, a: a.a * b.a };
}

/**
 * Convert straight alpha to premultiplied alpha. GPU blending is configured for
 * premultiplied source color, so straight textures are premultiplied in the
 * shader (and in the CPU reference rasterizer).
 */
export function premultiplyRgba(color) {
  return { r: color.r * color.a, g: color.g * color.a, b: color.b * color.a, a: color.a };
}

export function clamp01(value) {
  return Math.min(1, Math.max(0, value));
}

export function rgbaToArray(color) {
  return [color.r, color.g, color.b, color.a];
}

/** 8-bit rounding used by both the GPU readback comparison and the rasterizer. */
export function toByte(value) {
  return Math.max(0, Math.min(255, Math.round(value * 255)));
}

/** Convert a premultiplied color back to straight alpha for image output. */
export function unpremultiplyRgba(color) {
  if (color.a <= 1e-6) return { r: 0, g: 0, b: 0, a: 0 };
  return { r: color.r / color.a, g: color.g / color.a, b: color.b / color.a, a: color.a };
}