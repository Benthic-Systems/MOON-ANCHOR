import { normalizeAngle } from "./angles.js";

export function clamp(value, minimum, maximum) {
  return Math.min(maximum, Math.max(minimum, value));
}

export function lerp(from, to, t) {
  return from + (to - from) * t;
}

export function cubicBezier1D(p0, p1, p2, p3, t) {
  const u = 1 - t;
  return u * u * u * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t * t * t * p3;
}

/**
 * Solve the X component of a cubic Bezier easing curve for the parameter t.
 * Newton iteration with a bisection fallback.
 */
export function solveBezierParameter(x, cx1, cx2) {
  if (x <= 0) return 0;
  if (x >= 1) return 1;
  let t = x;
  for (let i = 0; i < 8; i += 1) {
    const current = cubicBezier1D(0, cx1, cx2, 1, t) - x;
    if (Math.abs(current) < 1e-7) return t;
    const derivative = 3 * (1 - t) * (1 - t) * cx1 + 6 * (1 - t) * t * (cx2 - cx1) + 3 * t * t * (1 - cx2);
    if (Math.abs(derivative) < 1e-9) break;
    t = clamp(t - current / derivative, 0, 1);
  }
  let low = 0;
  let high = 1;
  for (let i = 0; i < 40; i += 1) {
    const mid = (low + high) / 2;
    if (cubicBezier1D(0, cx1, cx2, 1, mid) < x) low = mid;
    else high = mid;
  }
  return (low + high) / 2;
}

/** Evaluate a cubic Bezier easing curve at x in [0, 1]. */
export function easeBezier(x, curve) {
  if (!Array.isArray(curve) || curve.length !== 4) throw new Error("Bezier curve must be [cx1, cy1, cx2, cy2].");
  const [cx1, cy1, cx2, cy2] = curve;
  const t = solveBezierParameter(x, cx1, cx2);
  return cubicBezier1D(0, cy1, cy2, 1, t);
}

/**
 * Sample a numeric keyframe list. Frames are sorted by time and use the curve
 * of the frame that starts each segment: "stepped", [cx1, cy1, cx2, cy2] or
 * linear (omitted).
 */
export function sampleKeyframedValue(frames, time) {
  if (!Array.isArray(frames) || frames.length === 0) throw new Error("At least one keyframe is required.");
  if (time <= frames[0].time) return frames[0].value;
  const last = frames[frames.length - 1];
  if (time >= last.time) return last.value;
  for (let i = 0; i < frames.length - 1; i += 1) {
    const from = frames[i];
    const to = frames[i + 1];
    if (time >= from.time && time <= to.time) {
      const span = to.time - from.time;
      if (span <= 0) return to.value;
      const t = (time - from.time) / span;
      if (from.curve === "stepped") return from.value;
      if (Array.isArray(from.curve)) return lerp(from.value, to.value, easeBezier(t, from.curve));
      return lerp(from.value, to.value, t);
    }
  }
  return last.value;
}

export { normalizeAngle };