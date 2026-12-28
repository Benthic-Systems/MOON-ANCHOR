import { RAD_TO_DEG, shortestAngleDelta } from "../math/angles.js";
import { refreshBoneAndSubtree, report } from "./pose.js";

function clamp(value, minimum, maximum) {
  return Math.max(minimum, Math.min(maximum, value));
}

function rotateBoneToWorldAngle(pose, index, desiredAngle, mix) {
  const bone = pose.bones[index];
  if (bone.inherit && bone.inherit !== "normal") {
    report(pose, "warning", "CONSTRAINT_IK_INHERIT", `IK bone "${bone.name}" has non-normal inheritance; Spine documentation states IK bones cannot disable inheritance.`, { bone: bone.name });
  }
  const world = pose.world[index];
  const current = Math.atan2(world.c, world.a);
  const delta = shortestAngleDelta(current, desiredAngle) * mix;
  bone.rotation += delta * RAD_TO_DEG;
  refreshBoneAndSubtree(pose, index);
}

function scaleBoneX(pose, index, factor, mix) {
  if (!Number.isFinite(factor) || factor <= 0) return;
  const bone = pose.bones[index];
  bone.scaleX *= 1 + (factor - 1) * mix;
  refreshBoneAndSubtree(pose, index);
}

function solveOneBone(pose, constraint, index, target, mix, params) {
  const world = pose.world[index];
  const origin = { x: world.tx, y: world.ty };
  const dx = target.x - origin.x;
  const dy = target.y - origin.y;
  const distance = Math.hypot(dx, dy);
  if (distance <= 1e-9) {
    report(pose, "warning", "CONSTRAINT_IK_DEGENERATE", `IK target coincides with bone "${pose.bones[index].name}".`, { bone: pose.bones[index].name });
    return;
  }
  rotateBoneToWorldAngle(pose, index, Math.atan2(dy, dx), mix);
  const bone = pose.bones[index];
  const worldLength = Math.abs(bone.length) * Math.hypot(pose.world[index].a, pose.world[index].c);
  if (worldLength > 1e-9) {
    if (constraint.stretch && distance > worldLength) scaleBoneX(pose, index, distance / worldLength, mix);
    else if (constraint.compress && distance < worldLength) scaleBoneX(pose, index, distance / worldLength, mix);
  }
}

function solveTwoBone(pose, constraint, firstIndex, secondIndex, target, mix, params) {
  const first = pose.bones[firstIndex];
  const second = pose.bones[secondIndex];
  if (second.parentIndex !== firstIndex) {
    report(pose, "warning", "CONSTRAINT_IK_CHAIN", "Two-bone IK expects the second bone to be a child of the first.", { first: first.name, second: second.name });
  }
  const root = { x: pose.world[firstIndex].tx, y: pose.world[firstIndex].ty };
  const dx = target.x - root.x;
  const dy = target.y - root.y;
  const rawDistance = Math.hypot(dx, dy);
  if (rawDistance <= 1e-9) {
    report(pose, "warning", "CONSTRAINT_IK_DEGENERATE", "IK target coincides with the chain root.", { bone: first.name });
    return;
  }

  let l1 = Math.abs(first.length) * Math.hypot(pose.world[firstIndex].a, pose.world[firstIndex].c);
  let l2 = Math.abs(second.length) * Math.hypot(pose.world[secondIndex].a, pose.world[secondIndex].c);
  if (l1 <= 1e-9 || l2 <= 1e-9) {
    report(pose, "warning", "CONSTRAINT_IK_DEGENERATE", "IK chain has zero bone length.", { bone: first.name });
    rotateBoneToWorldAngle(pose, firstIndex, Math.atan2(dy, dx), mix);
    return;
  }

  const maximum = l1 + l2;
  const minimum = Math.abs(l1 - l2);
  if (rawDistance > maximum && constraint.stretch) {
    const factor = rawDistance / maximum;
    scaleBoneX(pose, firstIndex, factor, mix);
  } else if (rawDistance < minimum && constraint.compress) {
    const factor = Math.max(rawDistance / minimum, 1e-6);
    scaleBoneX(pose, firstIndex, factor, mix);
  }

  l1 = Math.abs(first.length) * Math.hypot(pose.world[firstIndex].a, pose.world[firstIndex].c);
  l2 = Math.abs(second.length) * Math.hypot(pose.world[secondIndex].a, pose.world[secondIndex].c);
  const maximum2 = l1 + l2;
  const minimum2 = Math.abs(l1 - l2);
  const softness = clamp(constraint.softness || 0, 0, 1);
  let distance = rawDistance;
  if (distance > maximum2) distance = maximum2;
  if (distance < minimum2) distance = minimum2;
  if (softness > 0) distance = distance + (maximum2 - distance) * softness;

  const base = Math.atan2(dy, dx);
  const cosAngle = clamp((l1 * l1 + distance * distance - l2 * l2) / (2 * l1 * distance), -1, 1);
  const bend = (params.bendPositive ?? constraint.bendPositive) ? 1 : -1;
  // Bend direction is validated against the reference viewer: a native
  // bendPositive:false chain puts the joint on the base + acos side.
  const desiredFirst = base - Math.acos(cosAngle) * bend;
  rotateBoneToWorldAngle(pose, firstIndex, desiredFirst, mix);

  const secondWorld = pose.world[secondIndex];
  const desiredSecond = Math.atan2(target.y - secondWorld.ty, target.x - secondWorld.tx);
  rotateBoneToWorldAngle(pose, secondIndex, desiredSecond, mix);
}

export function applyIkConstraint(pose, constraint, params = {}) {
  const mix = clamp(params.mix ?? constraint.mix ?? 1, 0, 1);
  if (mix <= 0) return;
  const targetIndex = constraint.targetIndex;
  if (targetIndex === null || targetIndex === undefined) {
    report(pose, "warning", "CONSTRAINT_TARGET_MISSING", `IK constraint "${constraint.name}" has no target.`);
    return;
  }
  const targetWorld = pose.world[targetIndex];
  const target = { x: targetWorld.tx, y: targetWorld.ty };
  const indices = constraint.boneIndices.filter((index) => index !== null && index !== undefined);
  if (indices.length === 1) solveOneBone(pose, constraint, indices[0], target, mix, params);
  else if (indices.length === 2) solveTwoBone(pose, constraint, indices[0], indices[1], target, mix, params);
  else report(pose, "error", "CONSTRAINT_IK_CHAIN_LENGTH", `IK constraint "${constraint.name}" has unsupported chain length ${indices.length}.`);
}