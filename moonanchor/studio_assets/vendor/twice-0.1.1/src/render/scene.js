import { applyConstraints } from "../constraints/evaluate.js";
import { createPose } from "../constraints/pose.js";
import { applyAnimationToPose, drawOrderAt, slotStateAt } from "./animation.js";
import { buildAttachmentGeometry } from "./attachment.js";
import { isBlendModeSupported } from "./blend.js";
import { createRenderDiagnostics, RENDER_CODES } from "./diagnostics.js";

function polygonArea(points) {
  let area = 0;
  const count = points.length / 2;
  for (let index = 0; index < count; index += 1) {
    const next = (index + 1) % count;
    area += points[index * 2] * points[next * 2 + 1] - points[next * 2] * points[index * 2 + 1];
  }
  return area / 2;
}

/**
 * Build the deterministic draw list: slot order (with draw order timeline),
 * attachment visibility, colors, clipping ranges and world geometry.
 *
 * Clipping convention (derived from the RECORD data intent): a clipping
 * attachment starts a clip; every drawable in a slot after it in draw order,
 * up to and including the end slot, is clipped. Nested clips are supported.
 */
export function resolveSkin(skeleton, skinNames, diagnostics) {
  const names = (Array.isArray(skinNames) ? skinNames : [skinNames ?? "default"]).filter((name) => name !== null && name !== undefined);
  const merged = { name: names.join("+"), attachments: {}, sources: [] };
  for (const name of names) {
    const skin = skeleton.skinByName.get(name) ?? null;
    if (!skin) {
      diagnostics?.error(RENDER_CODES.SKIN_MISSING, `Skin "${name}" was not found.`, { skin: name });
      continue;
    }
    merged.sources.push(skin.name);
    for (const [slotName, attachments] of Object.entries(skin.attachments)) {
      merged.attachments[slotName] ||= {};
      Object.assign(merged.attachments[slotName], attachments);
    }
  }
  return merged;
}

export function buildScene({
  skeleton,
  atlas,
  animation = null,
  time = 0,
  skinName = "default",
  skinNames = null,
  pose = null,
  applyPoseConstraints = true,
  pathTolerance = undefined,
  textureVOrigin = "top-left",
  visibleSlots = null,
  diagnostics = null,
  degenerateDiagnostics = null,
}) {
  const diag = diagnostics ?? createRenderDiagnostics();
  const skin = resolveSkin(skeleton, skinNames ?? [skinName], diag);

  let workPose = pose;
  if (!workPose) {
    workPose = createPose(skeleton, { degenerateDiagnostics });
    if (animation) applyAnimationToPose(workPose, animation, time);
    if (applyPoseConstraints) {
      applyConstraints(workPose, skeleton.constraints, {
        activeSkinName: skin.sources[0] ?? skinName,
        animation,
        time,
        pathTolerance,
      });
    }
  }

  const { order } = drawOrderAt(skeleton.slots.length, animation, time);
  const drawables = [];
  const clips = [];
  const activeClips = [];
  const stats = { slotsVisited: 0, hidden: 0, drawables: 0, byType: {}, clips: 0, skipped: 0, errors: 0 };
  const isSlotVisible = (slotName) => {
    if (!visibleSlots) return true;
    const value = typeof visibleSlots.get === "function" ? visibleSlots.get(slotName) : visibleSlots[slotName];
    return value !== false;
  };

  const knownAttachmentAcrossSkins = (slotName, attachmentName) =>
    skeleton.skins.some((candidate) => candidate.attachments[slotName]?.[attachmentName]);

  for (let position = 0; position < order.length; position += 1) {
    // Clips are inclusive of their end slot, so pop once past it.
    let poppedOutOfOrder = false;
    while (activeClips.length > 0) {
      const top = clips[activeClips[activeClips.length - 1]];
      if (top.endPosition >= position) break;
      activeClips.pop();
      if (activeClips.some((clipIndex) => clips[clipIndex].endPosition < position)) poppedOutOfOrder = true;
    }
    if (poppedOutOfOrder) diag.warning(RENDER_CODES.DRAW_ORDER_INVALID, "Clipping ranges end out of nesting order.", {});

    const slotIndex = order[position];
    const slot = skeleton.slots[slotIndex];
    stats.slotsVisited += 1;
    if (!isSlotVisible(slot.name)) {
      stats.hidden += 1;
      continue;
    }
    const state = slotStateAt(slot, animation, time);
    if (!state.attachmentName) continue;
    const attachment = skin.attachments[slot.name]?.[state.attachmentName] ?? null;
    if (!attachment) {
      if (!knownAttachmentAcrossSkins(slot.name, state.attachmentName)) {
        diag.info(RENDER_CODES.ATTACHMENT_MISSING, `Slot "${slot.name}" references "${state.attachmentName}", which no skin defines.`, { slot: slot.name, attachment: state.attachmentName });
      }
      continue;
    }

    let blend = slot.blend || "normal";
    if (!isBlendModeSupported(blend)) {
      diag.warning(RENDER_CODES.BLEND_UNKNOWN, `Slot "${slot.name}" has unsupported blend mode "${blend}"; using normal.`, { slot: slot.name, blend });
      blend = "normal";
    }

    const geometry = buildAttachmentGeometry({
      skeleton,
      pose: workPose,
      attachment,
      atlas,
      slotBoneIndex: slot.boneIndex,
      slotColor: state.color,
      slotDark: slot.dark ?? null,
      animation,
      time,
      skinName: attachment.skin ?? skin.sources[0] ?? skinName,
      textureVOrigin,
      diagnostics: diag,
    });

    if (geometry.kind === "clip") {
      const endSlotIndex = slotIndexByName(skeleton, geometry.attachment.end);
      let endPosition = endSlotIndex === null ? -1 : order.indexOf(endSlotIndex, position + 1);
      if (endPosition < 0) {
        diag.warning(RENDER_CODES.CLIP_END_MISSING, `Clipping "${attachment.name}" end slot "${attachment.end}" was not found after its start; clipping to the end of draw order.`, { attachment: attachment.name, clip: attachment.name });
        endPosition = order.length - 1;
      }
      const area = polygonArea(geometry.polygon);
      if (Math.abs(area) < 1e-12) diag.warning(RENDER_CODES.CLIP_POLYGON_INVALID, `Clipping "${attachment.name}" has zero area.`, { attachment: attachment.name });
      if (geometry.attachment.extras?.inverse) diag.warning(RENDER_CODES.CLIP_INVERSE_UNSUPPORTED, `Clipping "${attachment.name}" requests inverse clipping, which is not supported; normal clipping applies.`, { attachment: attachment.name, clip: attachment.name });
      clips.push({
        clipIndex: clips.length,
        attachmentName: attachment.name,
        slotName: slot.name,
        endSlotName: geometry.attachment.end,
        startPosition: position,
        endPosition,
        polygon: geometry.polygon,
        area,
      });
      activeClips.push(clips.length - 1);
      stats.clips += 1;
      continue;
    }

    if (geometry.kind === "skip") {
      stats.skipped += 1;
      continue;
    }
    if (geometry.kind === "error") {
      stats.errors += 1;
      continue;
    }

    const triangleCount = Math.floor((geometry.triangles?.length ?? 0) / 3);
    if (triangleCount === 0 || geometry.vertexCount === 0) {
      stats.skipped += 1;
      continue;
    }
    drawables.push({
      slotIndex,
      slotName: slot.name,
      position,
      attachment,
      attachmentType: geometry.attachmentType,
      blend,
      pageIndex: geometry.pageIndex,
      pageName: geometry.pageName,
      region: geometry.region,
      positions: geometry.positions,
      uvs: geometry.uvs,
      triangles: geometry.triangles,
      vertexCount: geometry.vertexCount,
      color: geometry.slotColor,
      dark: geometry.dark,
      clipStack: activeClips.slice(),
      deformSource: geometry.deformSource,
      linkedSource: geometry.linkedSource,
    });
    stats.drawables += 1;
    stats.byType[geometry.attachmentType] = (stats.byType[geometry.attachmentType] || 0) + 1;
  }

  return { pose: workPose, skin, drawables, clips, diagnostics: diag, stats, order };
}

function slotIndexByName(skeleton, name) {
  if (!name) return null;
  const index = skeleton.slotIndexByName.get(name);
  return index === undefined ? null : index;
}