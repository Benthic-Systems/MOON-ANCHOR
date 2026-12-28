import { DEG_TO_RAD, RAD_TO_DEG, shortestAngleDelta } from "../math/angles.js";
import { decompose, identity, invert, multiply } from "../math/affine.js";
import { createPathGeometry, evaluatePath } from "../geometry/index.js";
import { refreshBoneAndSubtree, refreshSubtree, report } from "./pose.js";

/**
 * Resolve a slot's active attachment, including an animation-driven slot
 * attachment timeline at the given time.
 */
export function resolveSlotAttachment(pose, slotName, animation = null, time = 0, activeSkinName = "default") {
  const slotIndex = pose.skeleton.slotIndexByName.get(slotName);
  if (slotIndex === undefined) return null;
  const slot = pose.skeleton.slots[slotIndex];
  let attachmentName = slot.attachment;
  const timeline = animation?.slots?.[slotName]?.attachment;
  if (timeline) {
    let chosen = attachmentName;
    for (const frame of timeline.frames) {
      if (frame.time <= time) chosen = frame.values.name;
    }
    attachmentName = chosen;
  }
  if (!attachmentName) return null;
  return pose.skeleton.attachmentLookup(activeSkinName, slotName, attachmentName)
    ?? pose.skeleton.attachmentLookup("default", slotName, attachmentName);
}

function boneWorldLength(pose, index) {
  const bone = pose.bones[index];
  const world = pose.world[index];
  return Math.abs(bone.length) * Math.hypot(world.a, world.c);
}

function chainWorldLength(pose, indices) {
  let total = 0;
  for (const index of indices) total += boneWorldLength(pose, index);
  return total;
}

function spacingStep(pose, index, mode, spacing, totalLength, chainLength, spacesCount) {
  const worldLength = boneWorldLength(pose, index);
  const boneLength = Math.abs(pose.bones[index].length);
  if (mode === "fixed") return spacing;
  if (mode === "percent") return spacing * totalLength;
  if (mode === "proportional") return chainLength > 0 ? (worldLength * spacesCount * spacing) / chainLength : 0;
  // Native length mode scales the authored spacing with the bone's world scale.
  return boneLength > 1e-9 ? (boneLength + spacing) * (worldLength / boneLength) : worldLength + spacing;
}

/**
 * Apply a native 3.8.99 path constraint using WP6 path geometry.
 */
export function applyPathConstraint(pose, constraint, params = {}, options = {}) {
  const targetSlotIndex = constraint.targetIndex;
  if (targetSlotIndex === null || targetSlotIndex === undefined) {
    report(pose, "warning", "CONSTRAINT_TARGET_MISSING", `Path constraint "${constraint.name}" has no target slot.`);
    return;
  }
  const slot = pose.skeleton.slots[targetSlotIndex];
  const attachment = resolveSlotAttachment(pose, slot.name, options.animation, options.time ?? 0, options.activeSkinName);
  if (!attachment || attachment.type !== "path") {
    report(pose, "warning", "CONSTRAINT_PATH_TARGET_NOT_PATH", `Path constraint "${constraint.name}" target slot "${slot.name}" has no active path attachment.`, { constraint: constraint.name, slot: slot.name });
    return;
  }

  const geometry = createPathGeometry({
    attachment,
    worldTransforms: pose.world,
    slotBoneIndex: slot.boneIndex,
    tolerance: options.pathTolerance ?? 0.01,
  });
  for (const entry of geometry.diagnostics) report(pose, entry.severity, entry.code, entry.message, entry);
  const totalLength = geometry.totalLength;
  if (!(totalLength > 0)) {
    report(pose, "warning", "CONSTRAINT_PATH_DEGENERATE", `Path constraint "${constraint.name}" has zero path length.`, { constraint: constraint.name });
    return;
  }

  const position = params.position ?? constraint.position;
  const spacing = params.spacing ?? constraint.spacing;
  const rotateMix = params.rotateMix ?? constraint.rotateMix;
  const translateMix = params.translateMix ?? constraint.translateMix;
  const mixX = translateMix;
  const mixY = translateMix;
  const boneIndices = constraint.boneIndices.filter((index) => index !== null && index !== undefined);
  if (boneIndices.length === 0) return;

  const baseDistance = constraint.positionMode === "fixed" ? position : position * totalLength;
  const chainLength = chainWorldLength(pose, boneIndices);
  const constantSpeed = attachment.constantSpeed !== false;
  let distance = baseDistance;

  for (let index = 0; index < boneIndices.length; index += 1) {
    const boneIndex = boneIndices[index];
    const bone = pose.bones[boneIndex];
    const world = pose.world[boneIndex];
    const sampled = evaluatePath(geometry, distance / totalLength, { constantSpeed, lengthSource: options.lengthSource ?? "measured" });
    for (const entry of sampled.diagnostics) report(pose, entry.severity, entry.code, entry.message, entry);

    const step = index + 1 < boneIndices.length
      ? spacingStep(pose, boneIndex, constraint.spacingMode, spacing, totalLength, chainLength, Math.max(1, boneIndices.length - 1))
      : Math.max(boneWorldLength(pose, boneIndex), 1e-6);
    const nextDistance = distance + step;
    const next = evaluatePath(geometry, nextDistance / totalLength, { constantSpeed, lengthSource: options.lengthSource ?? "measured" });

    let desiredAngle;
    if (constraint.rotateMode === "tangent") desiredAngle = sampled.tangent.angle + (constraint.rotation || 0) * DEG_TO_RAD;
    else desiredAngle = Math.atan2(next.y - sampled.y, next.x - sampled.x) + (constraint.rotation || 0) * DEG_TO_RAD;

    const currentAngle = Math.atan2(world.c, world.a);
    const delta = shortestAngleDelta(currentAngle, desiredAngle) * rotateMix;
    const cos = Math.cos(delta);
    const sin = Math.sin(delta);
    let a = cos * world.a - sin * world.c;
    let b = cos * world.b - sin * world.d;
    let c = sin * world.a + cos * world.c;
    let d = sin * world.b + cos * world.d;

    let scaleX = 1;
    if (constraint.rotateMode === "chainScale") {
      const currentLength = Math.abs(bone.length) * Math.hypot(a, c);
      const targetLength = Math.hypot(next.x - sampled.x, next.y - sampled.y);
      if (currentLength > 1e-9 && targetLength > 1e-9) scaleX = targetLength / currentLength;
    }

    const tx = world.tx + (sampled.x - world.tx) * mixX;
    const ty = world.ty + (sampled.y - world.ty) * mixY;
    const nextWorld = { a: a * scaleX, b, c: c * scaleX, d, tx, ty };
    if ((bone.inherit || "normal") === "normal") {
      const parentWorld = bone.parentIndex === null || bone.parentIndex === undefined ? identity() : pose.world[bone.parentIndex];
      const local = multiply(invert(parentWorld), nextWorld);
      const decomposed = decompose(local);
      bone.x = local.tx;
      bone.y = local.ty;
      bone.rotation = decomposed.rotation * RAD_TO_DEG;
      bone.scaleX = decomposed.scaleX;
      bone.scaleY = decomposed.reflection ? -decomposed.scaleY : decomposed.scaleY;
      bone.shearX = 0;
      bone.shearY = decomposed.shearY * RAD_TO_DEG;
      refreshBoneAndSubtree(pose, boneIndex);
    } else {
      pose.world[boneIndex] = nextWorld;
      refreshSubtree(pose, boneIndex);
      report(pose, "warning", "CONSTRAINT_PATH_INHERIT", `Path bone "${bone.name}" has non-normal inheritance; world transform was set directly.`, { bone: bone.name });
    }
    distance = nextDistance;
  }
}