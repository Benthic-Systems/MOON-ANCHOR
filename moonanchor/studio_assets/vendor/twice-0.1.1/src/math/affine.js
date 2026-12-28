/**
 * Affine 2D mathematics for the independent Spine 3.8.99 renderer.
 *
 * Convention: column vectors, y-up, with the matrix
 *
 *   | a b tx |
 *   | c d ty |
 *   | 0 0 1  |
 *
 * applied as x' = a*x + b*y + tx and y' = c*x + d*y + ty.
 */
import { normalizeAngle } from "./angles.js";

export const EPSILON = 1e-9;

export function identity() {
  return { a: 1, b: 0, c: 0, d: 1, tx: 0, ty: 0 };
}

export function translation(x, y) {
  return { a: 1, b: 0, c: 0, d: 1, tx: x, ty: y };
}

export function rotation(radians) {
  const cos = Math.cos(radians);
  const sin = Math.sin(radians);
  return { a: cos, b: -sin, c: sin, d: cos, tx: 0, ty: 0 };
}

export function scaling(scaleX, scaleY) {
  return { a: scaleX, b: 0, c: 0, d: scaleY, tx: 0, ty: 0 };
}

/** Compose two transforms: the result applies `right` first, then `left`. */
export function multiply(left, right) {
  return {
    a: left.a * right.a + left.b * right.c,
    b: left.a * right.b + left.b * right.d,
    c: left.c * right.a + left.d * right.c,
    d: left.c * right.b + left.d * right.d,
    tx: left.a * right.tx + left.b * right.ty + left.tx,
    ty: left.c * right.tx + left.d * right.ty + left.ty,
  };
}

export function apply(m, x, y) {
  return { x: m.a * x + m.b * y + m.tx, y: m.c * x + m.d * y + m.ty };
}

export function determinant(m) {
  return m.a * m.d - m.b * m.c;
}

export function invert(m) {
  const det = determinant(m);
  if (Math.abs(det) <= EPSILON) throw new Error("Cannot invert a singular affine matrix.");
  const inverse = 1 / det;
  return {
    a: m.d * inverse,
    b: -m.b * inverse,
    c: -m.c * inverse,
    d: m.a * inverse,
    tx: (m.b * m.ty - m.d * m.tx) * inverse,
    ty: (m.c * m.tx - m.a * m.ty) * inverse,
  };
}

/**
 * Flip the Y axis when needed so the determinant is non-negative.
 * The X axis is preserved, so the bone does not flip direction.
 */
export function removeReflection(m) {
  if (determinant(m) >= 0) return { ...m };
  return { ...m, b: -m.b, d: -m.d };
}

/** Decompose into X-axis angle, scale magnitudes, Y shear and reflection. */
export function decompose(m) {
  const xRotation = Math.atan2(m.c, m.a);
  const yRotation = Math.atan2(m.d, m.b);
  return {
    rotation: xRotation,
    scaleX: Math.hypot(m.a, m.c),
    scaleY: Math.hypot(m.b, m.d),
    shearY: normalizeAngle(yRotation - xRotation - Math.PI / 2),
    reflection: determinant(m) < 0,
  };
}