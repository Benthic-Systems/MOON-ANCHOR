import { DEG_TO_RAD } from "../math/angles.js";
import { apply } from "../math/affine.js";
import { computeWorldTransforms, inheritanceMatrix, localBoneMatrix, localMatrixForInheritance } from "../math/bone.js";

/** Create a mutable pose from the immutable skeleton model. */
export function createPose(skeleton, options = {}) {
  const bones = skeleton.bones.map((bone) => ({ ...bone }));
  const children = bones.map(() => []);
  bones.forEach((bone, index) => {
    if (bone.parentIndex !== null && bone.parentIndex !== undefined) children[bone.parentIndex].push(index);
  });
  const degenerateDiagnostics = options.degenerateDiagnostics ?? null;
  const degenerateThreshold = options.degenerateThreshold;
  return {
    skeleton,
    bones,
    children,
    world: computeWorldTransforms({ bones }, { diagnostics: degenerateDiagnostics, degenerateThreshold }),
    diagnostics: [],
    degenerateDiagnostics,
    degenerateThreshold,
  };
}

export function report(pose, severity, code, message, context = {}) {
  pose.diagnostics.push({ severity, code, message, ...context });
}

function computeChildWorld(parentWorld, bone, pose) {
  const mode = bone.inherit || "normal";
  const rotationRadians = (bone.rotation || 0) * DEG_TO_RAD;
  const inherited = inheritanceMatrix(parentWorld, mode, rotationRadians, {
    boneName: bone.name,
    diagnostics: pose?.degenerateDiagnostics ?? null,
    degenerateThreshold: pose?.degenerateThreshold,
  });
  const local = localMatrixForInheritance(bone, mode);
  const position = apply(parentWorld, bone.x || 0, bone.y || 0);
  return {
    a: inherited.a * local.a + inherited.b * local.c,
    b: inherited.a * local.b + inherited.b * local.d,
    c: inherited.c * local.a + inherited.d * local.c,
    d: inherited.c * local.b + inherited.d * local.d,
    tx: position.x,
    ty: position.y,
  };
}

/** Recompute descendants of a bone from its current world transform. */
export function refreshSubtree(pose, index) {
  const queue = [...pose.children[index]];
  while (queue.length > 0) {
    const childIndex = queue.shift();
    const bone = pose.bones[childIndex];
    pose.world[childIndex] = computeChildWorld(pose.world[bone.parentIndex], bone, pose);
    queue.push(...pose.children[childIndex]);
  }
}

/** Recompute one bone from its local values, then its descendants. */
export function refreshBoneAndSubtree(pose, index) {
  const bone = pose.bones[index];
  if (bone.parentIndex === null || bone.parentIndex === undefined) pose.world[index] = localBoneMatrix(bone);
  else pose.world[index] = computeChildWorld(pose.world[bone.parentIndex], bone, pose);
  refreshSubtree(pose, index);
}

/** Set a bone's world transform directly, then refresh descendants. */
export function setBoneWorld(pose, index, world) {
  pose.world[index] = world;
  refreshSubtree(pose, index);
}

export function clonePose(pose) {
  return {
    skeleton: pose.skeleton,
    bones: pose.bones.map((bone) => ({ ...bone })),
    children: pose.children.map((children) => children.slice()),
    world: pose.world.map((world) => ({ ...world })),
    diagnostics: [],
    degenerateDiagnostics: pose.degenerateDiagnostics,
    degenerateThreshold: pose.degenerateThreshold,
  };
}