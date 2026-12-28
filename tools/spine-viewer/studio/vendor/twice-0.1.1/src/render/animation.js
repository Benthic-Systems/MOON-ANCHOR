import { easeBezier } from "../math/interpolation.js";
import { computeWorldTransforms } from "../math/bone.js";
import { colorToRgba, multiplyRgba, WHITE } from "./color.js";

/**
 * Sample a timeline frame list with setup-pose semantics:
 * - before the first frame: null (keep the setup value)
 * - after the last frame: the last value
 * - between frames: interpolate with the starting frame's curve
 */
export function sampleTimeline(frames, time, read = (values) => values, mix = (a, b, t) => a + (b - a) * t) {
  if (!Array.isArray(frames) || frames.length === 0) return null;
  if (time < frames[0].time) return null;
  let from = frames[0];
  let to = null;
  for (let index = 1; index < frames.length; index += 1) {
    if (frames[index].time > time) { to = frames[index]; break; }
    from = frames[index];
  }
  const fromValue = read(from.values);
  if (!to) return fromValue;
  const span = to.time - from.time;
  if (span <= 0) return read(to.values);
  const t = (time - from.time) / span;
  if (from.curve?.type === "stepped") return fromValue;
  const eased = from.curve?.type === "bezier" ? easeBezier(t, from.curve.points) : t;
  return mix(fromValue, read(to.values), eased);
}

function mixNumber(a, b, t) {
  return a + (b - a) * t;
}

function mixColor(a, b, t) {
  return {
    r: mixNumber(a.r, b.r, t),
    g: mixNumber(a.g, b.g, t),
    b: mixNumber(a.b, b.b, t),
    a: mixNumber(a.a, b.a, t),
  };
}

/**
 * Last frame at or before the time; discrete timelines do not interpolate.
 * Returns undefined before the first frame (keep the setup value) and may
 * return null after it (an explicit "no attachment" frame).
 */
export function sampleDiscrete(frames, time, read = (values) => values) {
  if (!Array.isArray(frames) || frames.length === 0) return undefined;
  if (time < frames[0].time) return undefined;
  let value = read(frames[0].values);
  for (const frame of frames) {
    if (frame.time > time) break;
    value = read(frame.values);
  }
  return value;
}

/**
 * Apply bone timelines to a pose that is still in its setup state.
 * Rotation/translation/shear add to the setup value; scale multiplies it.
 * Returns the pose with recomputed world transforms.
 */
export function applyAnimationToPose(pose, animation, time) {
  if (!animation) return pose;
  const boneIndexByName = pose.skeleton?.boneIndexByName ?? new Map(pose.bones.map((bone) => [bone.name, bone.index]));
  for (const [boneName, kinds] of Object.entries(animation.bones || {})) {
    const boneIndex = boneIndexByName.get(boneName);
    if (boneIndex === undefined || boneIndex === null) continue;
    const bone = pose.bones[boneIndex];
    if (kinds.rotate) {
      const angle = sampleTimeline(kinds.rotate.frames, time, (values) => values.angle, mixNumber);
      if (angle !== null) bone.rotation = (bone.rotation || 0) + angle;
    }
    if (kinds.translate) {
      const x = sampleTimeline(kinds.translate.frames, time, (values) => values.x, mixNumber);
      const y = sampleTimeline(kinds.translate.frames, time, (values) => values.y, mixNumber);
      if (x !== null) bone.x = (bone.x || 0) + x;
      if (y !== null) bone.y = (bone.y || 0) + y;
    }
    if (kinds.scale) {
      const x = sampleTimeline(kinds.scale.frames, time, (values) => values.x, mixNumber);
      const y = sampleTimeline(kinds.scale.frames, time, (values) => values.y, mixNumber);
      if (x !== null) bone.scaleX = (bone.scaleX ?? 1) * x;
      if (y !== null) bone.scaleY = (bone.scaleY ?? 1) * y;
    }
    if (kinds.shear) {
      const x = sampleTimeline(kinds.shear.frames, time, (values) => values.x, mixNumber);
      const y = sampleTimeline(kinds.shear.frames, time, (values) => values.y, mixNumber);
      if (x !== null) bone.shearX = (bone.shearX || 0) + x;
      if (y !== null) bone.shearY = (bone.shearY || 0) + y;
    }
  }
  pose.world = computeWorldTransforms(pose, {
    diagnostics: pose.degenerateDiagnostics,
    degenerateThreshold: pose.degenerateThreshold,
  });
  return pose;
}

/** Resolve the slot's attachment name and color at a time. */
export function slotStateAt(slot, animation, time) {
  const timelines = animation?.slots?.[slot.name] ?? null;
  let attachmentName = slot.attachment;
  if (timelines?.attachment) {
    const name = sampleDiscrete(timelines.attachment.frames, time, (values) => values.name);
    if (name !== undefined) attachmentName = name;
  }
  let color = colorToRgba(slot.color, WHITE);
  if (timelines?.color) {
    const sampled = sampleTimeline(timelines.color.frames, time, (values) => values.color, mixColor);
    if (sampled) color = multiplyRgba(color, sampled);
  }
  return { attachmentName, color };
}

/**
 * Draw order for a time: start from the setup slot order, then apply the draw
 * order timeline offsets. Each offset removes its slot from the current order
 * and reinserts it `offset` positions later (negative moves it earlier),
 * clamped to the array. This is a derived interpretation of the documented
 * offset semantics.
 */
export function drawOrderAt(slotCount, animation, time) {
  const order = Array.from({ length: slotCount }, (_, index) => index);
  const frames = animation?.drawOrder?.frames;
  if (!Array.isArray(frames) || frames.length === 0) return { order, frame: null };
  let frame = null;
  for (const candidate of frames) if (candidate.time <= time) frame = candidate;
  if (!frame) return { order, frame: null };
  for (const entry of frame.values.offsets) {
    if (entry.slotIndex === null || entry.slotIndex === undefined) continue;
    const index = order.indexOf(entry.slotIndex);
    if (index < 0) continue;
    order.splice(index, 1);
    const target = Math.max(0, Math.min(order.length, index + entry.offset));
    order.splice(target, 0, entry.slotIndex);
  }
  return { order, frame };
}