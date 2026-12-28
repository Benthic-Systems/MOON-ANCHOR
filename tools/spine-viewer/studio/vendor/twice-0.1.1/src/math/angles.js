export const DEG_TO_RAD = Math.PI / 180;
export const RAD_TO_DEG = 180 / Math.PI;
export const TWO_PI = Math.PI * 2;

/** Wrap an angle to (-PI, PI]. */
export function normalizeAngle(radians) {
  let value = radians % TWO_PI;
  if (value <= -Math.PI) value += TWO_PI;
  else if (value > Math.PI) value -= TWO_PI;
  return value;
}

/** Signed shortest rotation from `from` to `to`, in radians. */
export function shortestAngleDelta(from, to) {
  return normalizeAngle(to - from);
}

/** Interpolate angles along the shortest rotation. */
export function lerpAngle(from, to, t) {
  return from + shortestAngleDelta(from, to) * t;
}