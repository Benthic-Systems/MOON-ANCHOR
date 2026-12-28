import { DEG_TO_RAD } from "./angles.js";
import { apply, determinant, EPSILON, identity, removeReflection } from "./affine.js";

export const INHERIT_MODES = Object.freeze([
  "normal",
  "onlyTranslation",
  "noRotationOrReflection",
  "noScale",
  "noScaleOrReflection",
]);

export const DEGENERATE_X_AXIS_THRESHOLD = 1e-9;
export const NO_ROTATION_DEGENERATE_FALLBACK = "SPINE_NO_ROTATION_DEGENERATE_FALLBACK";

/**
 * Collects structured diagnostics with per-code/per-bone deduplication so that
 * animation playback does not flood logs.
 */
export function createDiagnosticCollector({ onDiagnostic = null, maxPerKey = 1 } = {}) {
  if (!Number.isInteger(maxPerKey) || maxPerKey < 1) throw new Error("maxPerKey must be a positive integer.");
  const counts = new Map();
  const records = [];
  return {
    records,
    report(diagnostic) {
      const key = `${diagnostic.code}:${diagnostic.bone}`;
      const count = (counts.get(key) || 0) + 1;
      counts.set(key, count);
      if (count > maxPerKey) return { emitted: false, count };
      records.push(diagnostic);
      if (onDiagnostic) onDiagnostic(diagnostic);
      return { emitted: true, count };
    },
    countFor(code, bone) {
      return counts.get(`${code}:${bone}`) || 0;
    },
    totalReported() {
      let total = 0;
      for (const value of counts.values()) total += value;
      return total;
    },
  };
}

/** Local bone matrix from position, rotation, scale and shear (degrees). */
export function localBoneMatrix(bone) {
  const rotation = bone.rotation || 0;
  const shearX = bone.shearX || 0;
  const shearY = bone.shearY || 0;
  const scaleX = bone.scaleX ?? 1;
  const scaleY = bone.scaleY ?? 1;
  const rx = (rotation + shearX) * DEG_TO_RAD;
  const ry = (rotation + 90 + shearY) * DEG_TO_RAD;
  return {
    a: Math.cos(rx) * scaleX,
    b: Math.cos(ry) * scaleY,
    c: Math.sin(rx) * scaleX,
    d: Math.sin(ry) * scaleY,
    tx: bone.x || 0,
    ty: bone.y || 0,
  };
}

/**
 * Build an orthonormal frame whose X axis follows the parent transform of the
 * child's X direction. The Y axis is perpendicular; its sign preserves the
 * parent reflection for `noScale` or is forced proper for
 * `noScaleOrReflection`.
 */
function scaleFrame(parent, rotationRadians, ignoreReflection) {
  const base = ignoreReflection ? removeReflection(parent) : parent;
  const cos = Math.cos(rotationRadians);
  const sin = Math.sin(rotationRadians);
  const vx = base.a * cos + base.b * sin;
  const vy = base.c * cos + base.d * sin;
  const length = Math.hypot(vx, vy);
  const x = length > EPSILON ? { x: vx / length, y: vy / length } : { x: 1, y: 0 };
  const reflectionSign = ignoreReflection ? 1 : (determinant(parent) < 0 ? -1 : 1);
  return {
    a: x.x,
    b: -x.y * reflectionSign,
    c: x.y,
    d: x.x * reflectionSign,
    tx: 0,
    ty: 0,
  };
}

/**
 * Parent contribution to the child's linear transform for an inheritance mode.
 * `rotationRadians` is the child's local rotation, used by the scale-removing
 * modes. Translation is handled separately with the full parent transform.
 */
export function inheritanceMatrix(parent, mode = "normal", rotationRadians = 0, context = {}) {
  switch (mode) {
    case "normal":
      return { ...parent, tx: 0, ty: 0 };
    case "onlyTranslation":
      return identity();
    case "noRotationOrReflection": {
      const threshold = context.degenerateThreshold ?? DEGENERATE_X_AXIS_THRESHOLD;
      const xLength = Math.hypot(parent.a, parent.c);
      if (xLength > threshold) {
        const xAxis = { x: parent.a / xLength, y: parent.c / xLength };
        const yAxis = { x: -xAxis.y, y: xAxis.x };
        const firstScale = xLength;
        const secondScale = Math.abs(determinant(parent)) / xLength;
        return {
          a: firstScale * xAxis.x * xAxis.x + secondScale * yAxis.x * yAxis.x,
          b: firstScale * xAxis.x * xAxis.y + secondScale * yAxis.x * yAxis.y,
          c: firstScale * xAxis.y * xAxis.x + secondScale * yAxis.y * yAxis.x,
          d: firstScale * xAxis.y * xAxis.y + secondScale * yAxis.y * yAxis.y,
          tx: 0,
          ty: 0,
        };
      }
      const yLength = Math.hypot(parent.b, parent.d);
      const common = {
        code: NO_ROTATION_DEGENERATE_FALLBACK,
        severity: "warning",
        bone: context.boneName ?? null,
        mode,
        threshold,
        xLength,
        yLength,
        limitation: "noRotationOrReflection degenerate parent X axis; the Y-axis fallback is an independently chosen convention, not verified Spine 3.8.99 parity.",
      };
      if (yLength > threshold) {
        context.diagnostics?.report({ ...common, fallback: "y-axis" });
        const yAxis = { x: parent.b / yLength, y: parent.d / yLength };
        return {
          a: yLength * yAxis.x * yAxis.x,
          b: yLength * yAxis.x * yAxis.y,
          c: yLength * yAxis.y * yAxis.x,
          d: yLength * yAxis.y * yAxis.y,
          tx: 0,
          ty: 0,
        };
      }
      context.diagnostics?.report({ ...common, fallback: "zero" });
      return { a: 0, b: 0, c: 0, d: 0, tx: 0, ty: 0 };
    }
    case "noScale":
      return scaleFrame(parent, rotationRadians, false);
    case "noScaleOrReflection":
      return scaleFrame(parent, rotationRadians, true);
    default:
      throw new Error(`Unsupported bone inheritance mode: ${mode}`);
  }
}

/**
 * The local matrix remaining after inheritance. For the scale-removing modes
 * the local rotation is consumed by the parent-frame construction, so only
 * shear and scale remain.
 */
export function localMatrixForInheritance(bone, mode = "normal") {
  if (mode === "noScale" || mode === "noScaleOrReflection") {
    const shearX = (bone.shearX || 0) * DEG_TO_RAD;
    const shearY = (90 + (bone.shearY || 0)) * DEG_TO_RAD;
    const scaleX = bone.scaleX ?? 1;
    const scaleY = bone.scaleY ?? 1;
    return {
      a: Math.cos(shearX) * scaleX,
      b: Math.cos(shearY) * scaleY,
      c: Math.sin(shearX) * scaleX,
      d: Math.sin(shearY) * scaleY,
      tx: 0,
      ty: 0,
    };
  }
  return localBoneMatrix(bone);
}

/**
 * Compute world transforms for a skeleton whose bones are ordered parent-first.
 * Returns an array of affine matrices in bone order.
 */
export function computeWorldTransforms(skeleton, options = {}) {
  const bones = skeleton && skeleton.bones;
  if (!Array.isArray(bones)) throw new Error("Skeleton must have a bones array.");
  const indexByName = new Map();
  bones.forEach((bone, index) => {
    if (!bone || typeof bone.name !== "string" || bone.name === "") throw new Error(`Bone at index ${index} has no valid name.`);
    if (indexByName.has(bone.name)) throw new Error(`Duplicate bone name: ${bone.name}`);
    indexByName.set(bone.name, index);
  });

  const worldTransforms = new Array(bones.length);
  for (let i = 0; i < bones.length; i += 1) {
    const bone = bones[i];
    const local = localBoneMatrix(bone);
    if (bone.parent === undefined || bone.parent === null) {
      worldTransforms[i] = local;
      continue;
    }
    const parentIndex = indexByName.get(bone.parent);
    if (parentIndex === undefined) throw new Error(`Unknown parent bone: ${bone.parent}`);
    if (parentIndex >= i) throw new Error(`Parent bone "${bone.parent}" must precede child "${bone.name}".`);
    const parent = worldTransforms[parentIndex];
    const mode = bone.inherit || "normal";
    const rotationRadians = (bone.rotation || 0) * DEG_TO_RAD;
    const inherited = inheritanceMatrix(parent, mode, rotationRadians, {
      boneName: bone.name,
      diagnostics: options.diagnostics ?? null,
      degenerateThreshold: options.degenerateThreshold ?? DEGENERATE_X_AXIS_THRESHOLD,
    });
    const localRemainder = localMatrixForInheritance(bone, mode);
    const position = apply(parent, bone.x || 0, bone.y || 0);
    worldTransforms[i] = {
      a: inherited.a * localRemainder.a + inherited.b * localRemainder.c,
      b: inherited.a * localRemainder.b + inherited.b * localRemainder.d,
      c: inherited.c * localRemainder.a + inherited.d * localRemainder.c,
      d: inherited.c * localRemainder.b + inherited.d * localRemainder.d,
      tx: position.x,
      ty: position.y,
    };
  }
  return worldTransforms;
}