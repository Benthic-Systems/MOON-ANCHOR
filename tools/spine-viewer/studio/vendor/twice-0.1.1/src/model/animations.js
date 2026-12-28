import { finiteNumber, integerNumber, parseColor, parseCurve } from "./values.js";

const COMMON_FRAME_KEYS = ["time", "curve", "c2", "c3", "c4"];
const FRAME_KEYS = {
  rotate: [...COMMON_FRAME_KEYS, "angle"],
  translate: [...COMMON_FRAME_KEYS, "x", "y"],
  scale: [...COMMON_FRAME_KEYS, "x", "y"],
  shear: [...COMMON_FRAME_KEYS, "x", "y"],
  color: [...COMMON_FRAME_KEYS, "color"],
  attachment: ["time", "name"],
  deform: [...COMMON_FRAME_KEYS, "vertices", "offset"],
  drawOrder: ["time", "offsets"],
  event: ["time", "name", "int", "float", "string", "volume"],
  pathPosition: [...COMMON_FRAME_KEYS, "position"],
  pathSpacing: [...COMMON_FRAME_KEYS, "spacing"],
  pathMix: [...COMMON_FRAME_KEYS, "rotateMix", "translateMix"],
  ik: [...COMMON_FRAME_KEYS, "mix", "bendPositive"],
  transform: [...COMMON_FRAME_KEYS, "rotateMix", "translateMix", "scaleMix", "shearMix"],
};

function parseFrameList(frames, kind, diagnostics, context, readValues) {
  if (!Array.isArray(frames)) {
    diagnostics.error("SKELETON_ANIMATION_TIMELINE_INVALID", `Timeline "${kind}" must be an array.`, context);
    return [];
  }
  const known = new Set(FRAME_KEYS[kind] || COMMON_FRAME_KEYS);
  let previousTime = -Infinity;
  let missingTimesAfterFirst = 0;
  let sawMissingDecrease = false;
  const out = [];
  frames.forEach((frame, index) => {
    if (!frame || typeof frame !== "object" || Array.isArray(frame)) {
      diagnostics.error("SKELETON_ANIMATION_FRAME_INVALID", `Frame ${index} of "${kind}" is not an object.`, context);
      return;
    }
    const timeDeclared = frame.time !== undefined;
    const time = finiteNumber(frame.time, 0, diagnostics, context, "SKELETON_ANIMATION_TIME_INVALID");
    if (time < 0) diagnostics.warning("SKELETON_ANIMATION_TIME_NEGATIVE", `Negative keyframe time ${time}.`, context);
    if (!timeDeclared && index > 0 && time < previousTime) {
      missingTimesAfterFirst += 1;
      sawMissingDecrease = true;
    } else if (timeDeclared && time < previousTime && !sawMissingDecrease) {
      diagnostics.warning("SKELETON_ANIMATION_TIME_ORDER", `Keyframe times are not increasing in "${kind}".`, context);
    }
    if (timeDeclared) previousTime = time;
    const extras = {};
    for (const key of Object.keys(frame)) {
      if (known.has(key)) diagnostics.field(`animation.frame.${kind}`, key, "supported", context);
      else {
        extras[key] = frame[key];
        diagnostics.field(`animation.frame.${kind}`, key, "unresolved", context);
      }
    }
    out.push({ time, timeDeclared, curve: parseCurve(frame, diagnostics, context), values: readValues(frame, index), extras });
  });
  if (missingTimesAfterFirst > 0) {
    diagnostics.warning("SKELETON_ANIMATION_TIME_MISSING", `${missingTimesAfterFirst} keyframes after the first omit "time" in "${kind}"; source order is preserved and the playback interpretation is unresolved.`, { ...context, count: missingTimesAfterFirst });
  }
  return out;
}

function timeline(type, target, targetIndex, frames, defaults = {}) {
  return {
    type,
    target,
    targetIndex,
    frames,
    duration: frames.reduce((max, frame) => Math.max(max, frame.time), 0),
    defaults,
  };
}

function parseBoneSection(section, context, diagnostics, result) {
  for (const [boneName, timelines] of Object.entries(section || {})) {
    const boneIndex = context.boneIndexByName.get(boneName) ?? null;
    if (boneIndex === null) diagnostics.error("SKELETON_ANIMATION_BONE_UNKNOWN", `Animation targets unknown bone "${boneName}".`, { bone: boneName });
    const bone = boneIndex === null ? null : context.bones[boneIndex];
    for (const [kind, frames] of Object.entries(timelines || {})) {
      const supportedKind = ["rotate", "translate", "scale", "shear"].includes(kind);
      diagnostics.field("animation.bones", kind, supportedKind ? "supported" : "unresolved", { bone: boneName });
      if (!supportedKind) {
        result.extras[`bones.${boneName}.${kind}`] = frames;
        continue;
      }
      const parsed = parseFrameList(frames, kind, diagnostics, { bone: boneName }, (frame) => {
        if (kind === "rotate") return { angle: finiteNumber(frame.angle, 0, diagnostics, { bone: boneName }, "SKELETON_ANIMATION_NUMBER_INVALID") };
        if (kind === "scale") return { x: finiteNumber(frame.x, 1, diagnostics, { bone: boneName }, "SKELETON_ANIMATION_NUMBER_INVALID"), y: finiteNumber(frame.y, 1, diagnostics, { bone: boneName }, "SKELETON_ANIMATION_NUMBER_INVALID") };
        return { x: finiteNumber(frame.x, 0, diagnostics, { bone: boneName }, "SKELETON_ANIMATION_NUMBER_INVALID"), y: finiteNumber(frame.y, 0, diagnostics, { bone: boneName }, "SKELETON_ANIMATION_NUMBER_INVALID") };
      });
      result.bones[boneName] ||= {};
      result.bones[boneName][kind] = timeline(kind, boneName, boneIndex, parsed, {
        setup: bone ? { x: bone.x, y: bone.y, rotation: bone.rotation, scaleX: bone.scaleX, scaleY: bone.scaleY, shearX: bone.shearX, shearY: bone.shearY } : null,
        semantics: kind === "scale" ? "multiply setup" : "add to setup",
      });
    }
  }
}

function parseSlotSection(section, context, diagnostics, result) {
  for (const [slotName, timelines] of Object.entries(section || {})) {
    const slotIndex = context.slotIndexByName.get(slotName) ?? null;
    if (slotIndex === null) diagnostics.error("SKELETON_ANIMATION_SLOT_UNKNOWN", `Animation targets unknown slot "${slotName}".`, { slot: slotName });
    for (const [kind, frames] of Object.entries(timelines || {})) {
      if (kind === "color") {
        diagnostics.field("animation.slots", kind, "supported", { slot: slotName });
        const parsed = parseFrameList(frames, "color", diagnostics, { slot: slotName }, (frame) => ({
          color: frame.color === undefined ? null : parseColor(frame.color, diagnostics, { slot: slotName }),
        }));
        result.slots[slotName] ||= {};
        result.slots[slotName].color = timeline("color", slotName, slotIndex, parsed);
      } else if (kind === "attachment") {
        diagnostics.field("animation.slots", kind, "supported", { slot: slotName });
        const parsed = parseFrameList(frames, "attachment", diagnostics, { slot: slotName }, (frame) => ({ name: frame.name ?? null }));
        result.slots[slotName] ||= {};
        result.slots[slotName].attachment = timeline("attachment", slotName, slotIndex, parsed);
      } else {
        diagnostics.field("animation.slots", kind, "unresolved", { slot: slotName });
        result.extras[`slots.${slotName}.${kind}`] = frames;
      }
    }
  }
}

function parseDeformSection(section, context, diagnostics, result) {
  for (const [skinName, slotMap] of Object.entries(section || {})) {
    if (!context.skinByName.has(skinName)) {
      diagnostics.error("SKELETON_ANIMATION_DEFORM_SKIN_UNKNOWN", `Deform timeline references unknown skin "${skinName}".`, { skin: skinName });
    }
    for (const [slotName, attachmentMap] of Object.entries(slotMap || {})) {
      if (!context.slotIndexByName.has(slotName)) diagnostics.error("SKELETON_ANIMATION_DEFORM_SLOT_UNKNOWN", `Deform timeline references unknown slot "${slotName}".`, { slot: slotName });
      for (const [attachmentName, frames] of Object.entries(attachmentMap || {})) {
        const attachment = context.attachmentLookup(skinName, slotName, attachmentName);
        if (!attachment) diagnostics.error("SKELETON_ANIMATION_DEFORM_ATTACHMENT_UNKNOWN", `Deform timeline references unknown attachment "${attachmentName}".`, { slot: slotName, attachment: attachmentName });
        const parsed = parseFrameList(frames, "deform", diagnostics, { slot: slotName, attachment: attachmentName }, (frame) => {
          const source = Array.isArray(frame.vertices) ? "vertices" : Array.isArray(frame.offset) ? "offset" : "none";
          const offsets = source === "vertices" ? frame.vertices.slice() : source === "offset" ? frame.offset.slice() : [];
          const expectedLength = attachment && Number.isInteger(attachment.deformLength) ? attachment.deformLength : null;
          if (expectedLength !== null && offsets.length > expectedLength) {
            diagnostics.warning("SKELETON_ANIMATION_DEFORM_LENGTH", `Deform offsets ${offsets.length} exceed attachment deform length ${expectedLength}.`, { attachment: attachmentName });
          }
          return { offsets, source, expectedLength, truncated: expectedLength !== null && offsets.length < expectedLength };
        });
        result.deform[skinName] ||= {};
        result.deform[skinName][slotName] ||= {};
        result.deform[skinName][slotName][attachmentName] = timeline("deform", attachmentName, null, parsed);
      }
    }
  }
}

function parseDrawOrderSection(section, context, diagnostics, result) {
  const frames = parseFrameList(section, "drawOrder", diagnostics, {}, (frame) => ({
    offsets: Array.isArray(frame.offsets) ? frame.offsets.map((entry) => {
      const slotIndex = context.slotIndexByName.get(entry.slot) ?? null;
      if (slotIndex === null) diagnostics.error("SKELETON_ANIMATION_DRAW_ORDER_SLOT_UNKNOWN", `Draw order references unknown slot "${entry.slot}".`, { slot: entry.slot });
      return { slot: entry.slot, slotIndex, offset: integerNumber(entry.offset, 0, diagnostics, { slot: entry.slot }, "SKELETON_ANIMATION_NUMBER_INVALID") };
    }) : [],
  }));
  result.drawOrder = timeline("drawOrder", null, null, frames);
}

function parseEventSection(section, context, diagnostics, result) {
  const frames = parseFrameList(section, "event", diagnostics, {}, (frame) => ({
    name: frame.name ?? null,
    int: integerNumber(frame.int, 0, diagnostics, { event: frame.name }, "SKELETON_ANIMATION_NUMBER_INVALID"),
    float: finiteNumber(frame.float, 0, diagnostics, { event: frame.name }, "SKELETON_ANIMATION_NUMBER_INVALID"),
    string: frame.string ?? "",
    volume: finiteNumber(frame.volume, 1, diagnostics, { event: frame.name }, "SKELETON_ANIMATION_NUMBER_INVALID"),
  }));
  for (const frame of frames) {
    if (frame.values.name && context.eventByName && !context.eventByName.has(frame.values.name)) {
      diagnostics.once("warning", "SKELETON_ANIMATION_EVENT_UNKNOWN", `Animation event "${frame.values.name}" is not declared.`, { event: frame.values.name }, `event:${frame.values.name}`);
    }
  }
  result.events = timeline("event", null, null, frames);
}

function parsePathSection(section, context, diagnostics, result) {
  for (const [constraintName, groups] of Object.entries(section || {})) {
    const constraint = context.pathConstraintByName.get(constraintName) || null;
    if (!constraint) diagnostics.error("SKELETON_ANIMATION_PATH_CONSTRAINT_UNKNOWN", `Unknown path constraint "${constraintName}".`, { constraint: constraintName });
    for (const [kind, frames] of Object.entries(groups || {})) {
      const key = kind === "position" ? "pathPosition" : kind === "spacing" ? "pathSpacing" : kind === "mix" ? "pathMix" : null;
      if (!key) {
        diagnostics.field("animation.path", kind, "unresolved", { constraint: constraintName });
        result.extras[`path.${constraintName}.${kind}`] = frames;
        continue;
      }
      diagnostics.field("animation.path", kind, "supported", { constraint: constraintName });
      const parsed = parseFrameList(frames, key, diagnostics, { constraint: constraintName }, (frame) => {
        if (key === "pathPosition") return { position: finiteNumber(frame.position, constraint?.position ?? 0, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID") };
        if (key === "pathSpacing") return { spacing: finiteNumber(frame.spacing, constraint?.spacing ?? 0, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID") };
        return { rotateMix: finiteNumber(frame.rotateMix, constraint?.rotateMix ?? 1, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID"), translateMix: finiteNumber(frame.translateMix, constraint?.translateMix ?? 1, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID") };
      });
      result.path[constraintName] ||= {};
      result.path[constraintName][kind] = timeline(key, constraintName, null, parsed);
    }
  }
}

function parseIkSection(section, context, diagnostics, result) {
  for (const [constraintName, frames] of Object.entries(section || {})) {
    const constraint = context.ikConstraintByName.get(constraintName) || null;
    if (!constraint) diagnostics.error("SKELETON_ANIMATION_IK_CONSTRAINT_UNKNOWN", `Unknown IK constraint "${constraintName}".`, { constraint: constraintName });
    const parsed = parseFrameList(frames, "ik", diagnostics, { constraint: constraintName }, (frame) => ({
      mix: finiteNumber(frame.mix, constraint?.mix ?? 1, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID"),
      bendPositive: frame.bendPositive === undefined ? (constraint?.bendPositive ?? true) : Boolean(frame.bendPositive),
    }));
    result.ik[constraintName] = timeline("ik", constraintName, null, parsed);
  }
}

function parseTransformSection(section, context, diagnostics, result) {
  for (const [constraintName, frames] of Object.entries(section || {})) {
    const constraint = context.transformConstraintByName.get(constraintName) || null;
    if (!constraint) diagnostics.error("SKELETON_ANIMATION_TRANSFORM_CONSTRAINT_UNKNOWN", `Unknown transform constraint "${constraintName}".`, { constraint: constraintName });
    const parsed = parseFrameList(frames, "transform", diagnostics, { constraint: constraintName }, (frame) => ({
      rotateMix: finiteNumber(frame.rotateMix, constraint?.rotateMix ?? 1, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID"),
      translateMix: finiteNumber(frame.translateMix, constraint?.translateMix ?? 1, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID"),
      scaleMix: finiteNumber(frame.scaleMix, constraint?.scaleMix ?? 1, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID"),
      shearMix: finiteNumber(frame.shearMix, constraint?.shearMix ?? 1, diagnostics, { constraint: constraintName }, "SKELETON_ANIMATION_NUMBER_INVALID"),
    }));
    result.transform[constraintName] = timeline("transform", constraintName, null, parsed);
  }
}

function maxTime(value) {
  if (Array.isArray(value)) return value.reduce((max, entry) => Math.max(max, maxTime(entry)), 0);
  if (value && typeof value === "object") {
    if (typeof value.time === "number") return value.time;
    let max = 0;
    for (const child of Object.values(value)) max = Math.max(max, maxTime(child));
    return max;
  }
  return 0;
}

export function parseAnimations(rawAnimations, context, diagnostics) {
  const animations = [];
  const animationByName = new Map();
  if (rawAnimations === undefined || rawAnimations === null) return { animations, animationByName };
  if (typeof rawAnimations !== "object" || Array.isArray(rawAnimations)) {
    diagnostics.error("SKELETON_ANIMATIONS_INVALID", "Animations must be an object keyed by name.", {});
    return { animations, animationByName };
  }
  for (const [name, raw] of Object.entries(rawAnimations)) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      diagnostics.error("SKELETON_ANIMATION_INVALID", `Animation "${name}" is not an object.`, { animation: name });
      continue;
    }
    const result = { name, bones: {}, slots: {}, deform: {}, drawOrder: null, events: null, path: {}, ik: {}, transform: {}, extras: {}, duration: 0 };
    const knownSections = new Set(["bones", "slots", "deform", "drawOrder", "events", "path", "ik", "transform"]);
    for (const key of Object.keys(raw)) {
      if (knownSections.has(key)) diagnostics.field("animation.section", key, "supported", { animation: name });
      else {
        diagnostics.field("animation.section", key, "unresolved", { animation: name });
        result.extras[key] = raw[key];
      }
    }
    parseBoneSection(raw.bones, context, diagnostics, result);
    parseSlotSection(raw.slots, context, diagnostics, result);
    parseDeformSection(raw.deform, context, diagnostics, result);
    if (raw.drawOrder !== undefined) parseDrawOrderSection(raw.drawOrder, context, diagnostics, result);
    if (raw.events !== undefined) parseEventSection(raw.events, context, diagnostics, result);
    parsePathSection(raw.path, context, diagnostics, result);
    parseIkSection(raw.ik, context, diagnostics, result);
    parseTransformSection(raw.transform, context, diagnostics, result);
    result.duration = maxTime(result);
    animations.push(result);
    animationByName.set(name, result);
  }
  return { animations, animationByName };
}