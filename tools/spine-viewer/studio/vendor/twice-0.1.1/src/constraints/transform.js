import { DEG_TO_RAD, normalizeAngle, RAD_TO_DEG, shortestAngleDelta } from "../math/angles.js";
import { decompose, determinant, identity, invert, multiply } from "../math/affine.js";
import { localBoneMatrix } from "../math/bone.js";
import { refreshBoneAndSubtree, report } from "./pose.js";

function matrixDecomposition(matrix) {
  return { ...decompose(matrix), tx: matrix.tx, ty: matrix.ty };
}

/**
 * Put reflection into a signed Y scale so the decomposition can be
 * reconstructed. The Y-axis angle is compensated by PI.
 */
function signedScale(decomposition) {
  if (!decomposition.reflection) return decomposition;
  return {
    ...decomposition,
    scaleY: -decomposition.scaleY,
    shearY: normalizeAngle(decomposition.shearY - Math.PI),
  };
}

/**
 * Apply a native 3.8.99 transform constraint.
 *
 * World mode converts the target into the constrained bone's parent space.
 * Local mode uses the target's local matrix. Absolute mode moves toward the
 * goal; relative mode adds the goal to the current value. Offsets are applied
 * in the goal frame before mixing.
 */
export function applyTransformConstraint(pose, constraint, params = {}) {
  const targetIndex = constraint.targetIndex;
  if (targetIndex === null || targetIndex === undefined) {
    report(pose, "warning", "CONSTRAINT_TARGET_MISSING", `Transform constraint "${constraint.name}" has no target.`);
    return;
  }
  const targetWorld = pose.world[targetIndex];
  const targetLocal = localBoneMatrix(pose.bones[targetIndex]);
  const mixRotate = params.rotateMix ?? constraint.rotateMix;
  const mixX = params.translateMix ?? constraint.translateMix;
  const mixY = params.translateMix ?? constraint.translateMix;
  const mixScaleX = params.scaleMix ?? constraint.scaleMix;
  const mixScaleY = params.scaleMix ?? constraint.scaleMix;
  const mixShear = params.shearMix ?? constraint.shearMix;
  if (mixRotate === 0 && mixX === 0 && mixY === 0 && mixScaleX === 0 && mixScaleY === 0 && mixShear === 0) return;

  const reflection = determinant(targetWorld) < 0 ? -1 : 1;
  for (const boneIndex of constraint.boneIndices) {
    if (boneIndex === null || boneIndex === undefined) continue;
    const bone = pose.bones[boneIndex];
    const parentWorld = bone.parentIndex === null || bone.parentIndex === undefined ? identity() : pose.world[bone.parentIndex];
    let goalMatrix;
    if (constraint.local) {
      goalMatrix = targetLocal;
    } else {
      try {
        goalMatrix = multiply(invert(parentWorld), targetWorld);
      } catch {
        report(pose, "error", "CONSTRAINT_SINGULAR_PARENT", `Transform constraint "${constraint.name}" has a singular parent transform.`, { bone: bone.name });
        continue;
      }
    }

    const goal = signedScale(matrixDecomposition(goalMatrix));
    goal.rotation += (constraint.rotation || 0) * DEG_TO_RAD * reflection;
    goal.shearY += (constraint.shearY || 0) * DEG_TO_RAD * reflection;
    const offsetX = constraint.x || 0;
    const offsetY = constraint.y || 0;
    goal.tx += goalMatrix.a * offsetX + goalMatrix.b * offsetY;
    goal.ty += goalMatrix.c * offsetX + goalMatrix.d * offsetY;
    goal.scaleX += constraint.scaleX || 0;
    goal.scaleY += constraint.scaleY || 0;

    const local = localBoneMatrix(bone);
    const current = signedScale(matrixDecomposition(local));
    const mixScalar = (from, to, amount) => {
      if (!amount) return from;
      return constraint.relative ? from + to * amount : from + (to - from) * amount;
    };
    const mixAngle = (from, to, amount) => {
      if (!amount) return from;
      return constraint.relative ? from + shortestAngleDelta(0, to) * amount : from + shortestAngleDelta(from, to) * amount;
    };
    // Relative scale is a multiplicative blend: from * (1 + (to - 1) * amount).
    const mixScale = (from, to, amount) => {
      if (!amount) return from;
      return constraint.relative ? from * (1 + (to - 1) * amount) : from + (to - from) * amount;
    };

    const rotation = mixAngle(current.rotation, goal.rotation, mixRotate);
    const shearY = mixAngle(current.shearY, goal.shearY, mixShear);
    const scaleX = mixScale(current.scaleX, goal.scaleX, mixScaleX);
    const scaleY = mixScale(current.scaleY, goal.scaleY, mixScaleY);
    const x = mixScalar(current.tx, goal.tx, mixX);
    const y = mixScalar(current.ty, goal.ty, mixY);

    bone.shearX = 0;
    bone.rotation = rotation * RAD_TO_DEG;
    bone.shearY = shearY * RAD_TO_DEG;
    bone.scaleX = scaleX;
    bone.scaleY = scaleY;
    bone.x = x;
    bone.y = y;
    refreshBoneAndSubtree(pose, boneIndex);
  }
}