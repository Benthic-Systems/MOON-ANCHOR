import { easeBezier, lerp } from "../math/interpolation.js";

/** Sample a parsed deform timeline. Offsets are deltas from the setup pose. */
export function sampleDeformOffsets(timeline, time) {
  const frames = timeline?.frames ?? [];
  if (frames.length === 0) return [];
  if (time <= frames[0].time) return frames[0].values.offsets.slice();
  const last = frames[frames.length - 1];
  if (time >= last.time) return last.values.offsets.slice();
  for (let i = 0; i < frames.length - 1; i += 1) {
    const from = frames[i];
    const to = frames[i + 1];
    if (time >= from.time && time <= to.time) {
      const span = to.time - from.time;
      const t = span <= 0 ? 1 : (time - from.time) / span;
      const a = from.values.offsets;
      const b = to.values.offsets;
      const count = Math.max(a.length, b.length);
      const out = new Array(count);
      for (let index = 0; index < count; index += 1) {
        const av = a[index] ?? 0;
        const bv = b[index] ?? 0;
        if (from.curve.type === "stepped") out[index] = av;
        else if (from.curve.type === "bezier") out[index] = lerp(av, bv, easeBezier(t, from.curve.points));
        else out[index] = lerp(av, bv, t);
      }
      return out;
    }
  }
  return last.values.offsets.slice();
}

/**
 * Find a deform timeline for an attachment, falling back to linked-mesh
 * parents. `parentChain` entries are "skin:slot:attachmentKey".
 */
export function findDeformTimeline(animation, skinName, slotName, attachmentKey, parentChain = []) {
  const direct = animation?.deform?.[skinName]?.[slotName]?.[attachmentKey];
  if (direct) return { timeline: direct, source: "direct", key: `${skinName}:${slotName}:${attachmentKey}` };
  for (const entry of parentChain) {
    const [skin, slot, key] = entry.split(":");
    const timeline = animation?.deform?.[skin]?.[slot]?.[key];
    if (timeline) return { timeline, source: "linked-parent", key: entry };
  }
  return null;
}

export function sampleAttachmentDeform({ animation, skinName, slotName, attachment, time }) {
  const found = findDeformTimeline(animation, skinName, slotName, attachment?.key, attachment?.parentChain ?? []);
  if (!found) return { offsets: [], source: "none", key: null };
  return { offsets: sampleDeformOffsets(found.timeline, time), source: found.source, key: found.key };
}