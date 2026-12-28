import { createDiagnostics } from "./diagnostics.js";
import { finiteNumber, integerNumber, parseColor } from "./values.js";
import { parseAttachment } from "./attachments.js";
import { parseConstraints } from "./constraints.js";
import { parseAnimations } from "./animations.js";

const KNOWN_TOP_LEVEL = new Set(["skeleton", "bones", "slots", "skins", "events", "animations", "transform", "path", "ik", "physics"]);
const INHERIT_MODES = new Set(["normal", "onlyTranslation", "noRotationOrReflection", "noScale", "noScaleOrReflection"]);
const SLOT_BLEND_MODES = new Set(["normal", "additive", "multiply", "screen"]);

function parseMetadata(raw, diagnostics) {
  const base = { spine: null, hash: null, width: 0, height: 0, x: 0, y: 0, fps: 30, images: null, audio: null };
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    diagnostics.error("SKELETON_METADATA_MISSING", "Skeleton metadata is missing.", {});
    return base;
  }
  const known = new Set(["spine", "hash", "width", "height", "x", "y", "fps", "images", "audio"]);
  for (const key of Object.keys(raw)) diagnostics.field("skeleton", key, known.has(key) ? "supported" : "unresolved");
  const spine = typeof raw.spine === "string" ? raw.spine : null;
  if (!spine) diagnostics.error("SKELETON_VERSION_MISSING", "Skeleton version is missing.", {});
  else if (!/^3\.8\./.test(spine)) diagnostics.error("SKELETON_VERSION_UNSUPPORTED", `Skeleton version "${spine}" is not native 3.8.x.`, { version: spine });
  return {
    spine,
    hash: raw.hash ?? null,
    width: finiteNumber(raw.width, 0, diagnostics, {}, "SKELETON_METADATA_NUMBER_INVALID"),
    height: finiteNumber(raw.height, 0, diagnostics, {}, "SKELETON_METADATA_NUMBER_INVALID"),
    x: finiteNumber(raw.x, 0, diagnostics, {}, "SKELETON_METADATA_NUMBER_INVALID"),
    y: finiteNumber(raw.y, 0, diagnostics, {}, "SKELETON_METADATA_NUMBER_INVALID"),
    fps: finiteNumber(raw.fps, 30, diagnostics, {}, "SKELETON_METADATA_NUMBER_INVALID"),
    images: raw.images ?? null,
    audio: raw.audio ?? null,
  };
}

function parseBones(rawBones, diagnostics) {
  const bones = [];
  const boneIndexByName = new Map();
  if (rawBones === undefined) return { bones, boneIndexByName };
  if (!Array.isArray(rawBones)) {
    diagnostics.error("SKELETON_BONES_INVALID", "Bones must be an array.", {});
    return { bones, boneIndexByName };
  }
  const known = new Set(["name", "parent", "length", "x", "y", "rotation", "scaleX", "scaleY", "shearX", "shearY", "transform", "color"]);
  rawBones.forEach((raw, index) => {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      diagnostics.error("SKELETON_BONE_INVALID", `Bone ${index} is not an object.`, { boneIndex: index });
      return;
    }
    const name = typeof raw.name === "string" && raw.name !== "" ? raw.name : null;
    if (!name) {
      diagnostics.error("SKELETON_BONE_NAME_MISSING", `Bone ${index} has no name.`, { boneIndex: index });
      return;
    }
    if (boneIndexByName.has(name)) {
      diagnostics.error("SKELETON_BONE_DUPLICATE", `Duplicate bone "${name}".`, { bone: name });
      return;
    }
    const parent = raw.parent ?? null;
    let parentIndex = null;
    if (parent !== null) {
      parentIndex = boneIndexByName.get(parent);
      if (parentIndex === undefined) {
        diagnostics.error("SKELETON_BONE_PARENT_UNKNOWN", `Bone "${name}" references unknown or later parent "${parent}".`, { bone: name, parent });
        parentIndex = null;
      }
    }
    const extras = {};
    for (const key of Object.keys(raw)) {
      if (key === "inherit") {
        extras[key] = raw[key];
        diagnostics.field("bone", key, "unsupported", { bone: name });
      } else if (known.has(key)) diagnostics.field("bone", key, "supported", { bone: name });
      else {
        extras[key] = raw[key];
        diagnostics.field("bone", key, "unresolved", { bone: name });
      }
    }
    let inherit = "normal";
    if (raw.transform !== undefined) {
      const value = String(raw.transform);
      if (INHERIT_MODES.has(value)) inherit = value;
      else diagnostics.warning("SKELETON_BONE_INHERIT_UNKNOWN", `Bone "${name}" has unknown inheritance "${value}".`, { bone: name });
    }
    bones.push({
      index,
      name,
      parent,
      parentIndex,
      length: finiteNumber(raw.length, 0, diagnostics, { bone: name }, "SKELETON_BONE_NUMBER_INVALID"),
      x: finiteNumber(raw.x, 0, diagnostics, { bone: name }, "SKELETON_BONE_NUMBER_INVALID"),
      y: finiteNumber(raw.y, 0, diagnostics, { bone: name }, "SKELETON_BONE_NUMBER_INVALID"),
      rotation: finiteNumber(raw.rotation, 0, diagnostics, { bone: name }, "SKELETON_BONE_NUMBER_INVALID"),
      scaleX: finiteNumber(raw.scaleX, 1, diagnostics, { bone: name }, "SKELETON_BONE_NUMBER_INVALID"),
      scaleY: finiteNumber(raw.scaleY, 1, diagnostics, { bone: name }, "SKELETON_BONE_NUMBER_INVALID"),
      shearX: finiteNumber(raw.shearX, 0, diagnostics, { bone: name }, "SKELETON_BONE_NUMBER_INVALID"),
      shearY: finiteNumber(raw.shearY, 0, diagnostics, { bone: name }, "SKELETON_BONE_NUMBER_INVALID"),
      inherit,
      color: parseColor(raw.color, diagnostics, { bone: name }),
      extras,
    });
    boneIndexByName.set(name, index);
  });
  return { bones, boneIndexByName };
}

function parseSlots(rawSlots, boneIndexByName, diagnostics) {
  const slots = [];
  const slotIndexByName = new Map();
  if (rawSlots === undefined) return { slots, slotIndexByName };
  if (!Array.isArray(rawSlots)) {
    diagnostics.error("SKELETON_SLOTS_INVALID", "Slots must be an array.", {});
    return { slots, slotIndexByName };
  }
  const known = new Set(["name", "bone", "attachment", "color", "dark", "blend"]);
  rawSlots.forEach((raw, index) => {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      diagnostics.error("SKELETON_SLOT_INVALID", `Slot ${index} is not an object.`, { slotIndex: index });
      return;
    }
    const name = typeof raw.name === "string" && raw.name !== "" ? raw.name : null;
    if (!name) {
      diagnostics.error("SKELETON_SLOT_NAME_MISSING", `Slot ${index} has no name.`, { slotIndex: index });
      return;
    }
    if (slotIndexByName.has(name)) {
      diagnostics.error("SKELETON_SLOT_DUPLICATE", `Duplicate slot "${name}".`, { slot: name });
      return;
    }
    const boneName = raw.bone ?? null;
    const boneIndex = boneName === null ? null : boneIndexByName.get(boneName) ?? null;
    if (boneName === null) diagnostics.error("SKELETON_SLOT_BONE_MISSING", `Slot "${name}" has no bone.`, { slot: name });
    else if (boneIndex === null) diagnostics.error("SKELETON_SLOT_BONE_UNKNOWN", `Slot "${name}" references unknown bone "${boneName}".`, { slot: name, bone: boneName });
    const extras = {};
    for (const key of Object.keys(raw)) {
      if (known.has(key)) diagnostics.field("slot", key, "supported", { slot: name });
      else { extras[key] = raw[key]; diagnostics.field("slot", key, "unresolved", { slot: name }); }
    }
    const blend = raw.blend === undefined ? "normal" : String(raw.blend);
    if (!SLOT_BLEND_MODES.has(blend)) diagnostics.warning("SKELETON_SLOT_BLEND_UNKNOWN", `Slot "${name}" has unknown blend mode "${blend}".`, { slot: name });
    slots.push({
      index,
      name,
      bone: boneName,
      boneIndex,
      attachment: raw.attachment ?? null,
      color: parseColor(raw.color ?? "ffffffff", diagnostics, { slot: name }),
      dark: parseColor(raw.dark, diagnostics, { slot: name }),
      blend,
      extras,
    });
    slotIndexByName.set(name, index);
  });
  return { slots, slotIndexByName };
}

function parseSkins(rawSkins, context, diagnostics) {
  const { boneCount, slotIndexByName, constraintMaps } = context;
  const skins = [];
  const skinByName = new Map();
  let list = rawSkins;
  if (list === undefined) list = [];
  else if (!Array.isArray(list)) {
    if (list && typeof list === "object") {
      diagnostics.warning("SKELETON_SKINS_OBJECT_FORM", "Skins are an object; native 3.8.99 uses an array. Parsing the legacy form explicitly.", {});
      list = Object.entries(list).map(([name, attachments]) => ({ name, attachments }));
    } else {
      diagnostics.error("SKELETON_SKINS_INVALID", "Skins must be an array.", {});
      list = [];
    }
  }
  list.forEach((raw, index) => {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      diagnostics.error("SKELETON_SKIN_INVALID", `Skin ${index} is not an object.`, { skinIndex: index });
      return;
    }
    const name = typeof raw.name === "string" && raw.name !== "" ? raw.name : `skin[${index}]`;
    if (skinByName.has(name)) {
      diagnostics.error("SKELETON_SKIN_DUPLICATE", `Duplicate skin "${name}".`, { skin: name });
      return;
    }
    const known = new Set(["name", "attachments", "bones", "ik", "transform", "path", "physics"]);
    const extras = {};
    for (const key of Object.keys(raw)) {
      if (key === "physics") {
        extras[key] = raw[key];
        diagnostics.field("skin", key, "unsupported", { skin: name });
      } else if (known.has(key)) diagnostics.field("skin", key, "supported", { skin: name });
      else { extras[key] = raw[key]; diagnostics.field("skin", key, "unresolved", { skin: name }); }
    }
    const attachments = {};
    if (raw.attachments !== undefined && (typeof raw.attachments !== "object" || Array.isArray(raw.attachments))) {
      diagnostics.error("SKELETON_SKIN_ATTACHMENTS_INVALID", `Skin "${name}" attachments must be an object.`, { skin: name });
    }
    for (const [slotName, rawSlotAttachments] of Object.entries(raw.attachments || {})) {
      const slotIndex = slotIndexByName.get(slotName);
      if (slotIndex === undefined) diagnostics.error("SKELETON_ATTACHMENT_SLOT_UNKNOWN", `Skin "${name}" references unknown slot "${slotName}".`, { skin: name, slot: slotName });
      attachments[slotName] = {};
      for (const [keyName, rawAttachment] of Object.entries(rawSlotAttachments || {})) {
        const attachment = parseAttachment(rawAttachment, {
          keyName,
          slotName,
          slotIndex: slotIndex ?? null,
          skinName: name,
          boneCount,
        }, diagnostics);
        if (attachment) attachments[slotName][attachment.key] = attachment;
      }
    }
    const constraints = {
      ik: Array.isArray(raw.ik) ? raw.ik.slice() : [],
      transform: Array.isArray(raw.transform) ? raw.transform.slice() : [],
      path: Array.isArray(raw.path) ? raw.path.slice() : [],
      physics: Array.isArray(raw.physics) ? raw.physics.slice() : [],
    };
    for (const type of ["ik", "transform", "path", "physics"]) {
      for (const constraintName of constraints[type]) {
        const map = constraintMaps[type];
        if (!map || !map.has(constraintName)) diagnostics.error("SKELETON_SKIN_CONSTRAINT_UNKNOWN", `Skin "${name}" references unknown ${type} constraint "${constraintName}".`, { skin: name, constraint: constraintName });
      }
    }
    const skin = { index, name, attachments, bones: Array.isArray(raw.bones) ? raw.bones.slice() : [], constraints, extras };
    skins.push(skin);
    skinByName.set(name, skin);
  });
  return { skins, skinByName };
}

function validateLinkedMeshes(skins, diagnostics) {
  const namesBySkin = new Map();
  for (const skin of skins) {
    const byName = new Map();
    for (const [slotName, attachments] of Object.entries(skin.attachments)) {
      for (const attachment of Object.values(attachments)) {
        const list = byName.get(attachment.key) || [];
        list.push({ slotName, attachment });
        byName.set(attachment.name, list);
      }
    }
    namesBySkin.set(skin.name, byName);
  }
  for (const skin of skins) {
    for (const [slotName, attachments] of Object.entries(skin.attachments)) {
      for (const attachment of Object.values(attachments)) {
        if (attachment.type !== "linkedmesh") continue;
        const seen = new Set([`${skin.name}:${slotName}:${attachment.name}`]);
        const chain = [];
        let current = attachment;
        while (current && current.type === "linkedmesh") {
          const parentSkinName = current.parentSkin || skin.name;
          const allCandidates = namesBySkin.get(parentSkinName)?.get(current.parent) || [];
          if (allCandidates.length === 0) {
            diagnostics.error("SKELETON_LINKED_MESH_PARENT_MISSING", `Linked mesh "${current.name}" has no parent "${current.parent}" in skin "${parentSkinName}".`, { attachment: current.name, parent: current.parent });
            break;
          }
          const sameSlot = allCandidates.filter((candidate) => candidate.slotName === current.slot);
          const candidates = sameSlot.length ? sameSlot : allCandidates;
          if (candidates.length > 1) diagnostics.warning("SKELETON_LINKED_MESH_PARENT_AMBIGUOUS", `Linked mesh "${current.name}" has multiple parents named "${current.parent}".`, { attachment: current.name });
          const parentEntry = candidates[0];
          const key = `${parentSkinName}:${parentEntry.slotName}:${parentEntry.attachment.key}`;
          if (seen.has(key)) {
            diagnostics.error("SKELETON_LINKED_MESH_CYCLE", `Linked mesh cycle at "${current.name}".`, { attachment: current.name });
            break;
          }
          seen.add(key);
          chain.push(key);
          current = parentEntry.attachment;
        }
        if (current && current.type !== "mesh" && current.type !== "linkedmesh") {
          diagnostics.error("SKELETON_LINKED_MESH_PARENT_TYPE", `Linked mesh "${attachment.name}" does not resolve to a mesh.`, { attachment: attachment.name });
        }
        if (attachment.deformLength === null && current && Number.isInteger(current.deformLength)) attachment.deformLength = current.deformLength;
        attachment.parentChain = chain;
      }
    }
  }
}

function validateSlotAttachments(slots, skins, diagnostics) {
  for (const slot of slots) {
    if (!slot.attachment) continue;
    let found = false;
    for (const skin of skins) {
      if (skin.attachments[slot.name]?.[slot.attachment]) {
        found = true;
        break;
      }
    }
    if (!found) diagnostics.warning("SKELETON_SLOT_ATTACHMENT_MISSING", `Slot "${slot.name}" references attachment "${slot.attachment}" that no skin defines.`, { slot: slot.name, attachment: slot.attachment });
  }
}

function validateClippingEnds(skins, slotIndexByName, diagnostics) {
  for (const skin of skins) {
    for (const attachments of Object.values(skin.attachments)) {
      for (const attachment of Object.values(attachments)) {
        if (attachment.type === "clipping" && attachment.end !== null && !slotIndexByName.has(attachment.end)) {
          diagnostics.error("SKELETON_CLIPPING_END_UNKNOWN", `Clipping "${attachment.name}" references unknown end slot "${attachment.end}".`, { attachment: attachment.name });
        }
      }
    }
  }
}

function validatePathTargets(pathConstraints, slots, skins, diagnostics) {
  for (const constraint of pathConstraints) {
    if (constraint.targetIndex === null) continue;
    const slot = slots[constraint.targetIndex];
    let hasPath = false;
    for (const skin of skins) {
      const attachment = skin.attachments[slot.name]?.[slot.attachment];
      if (attachment && attachment.type === "path") {
        hasPath = true;
        break;
      }
    }
    if (!hasPath) diagnostics.warning("SKELETON_PATH_TARGET_NOT_PATH", `Path constraint "${constraint.name}" target slot "${constraint.target}" has no path attachment.`, { constraint: constraint.name });
  }
}

function parseEvents(rawEvents, diagnostics) {
  const events = [];
  const eventByName = new Map();
  if (rawEvents === undefined) return { events, eventByName };
  let entries = [];
  if (Array.isArray(rawEvents)) {
    diagnostics.error("SKELETON_EVENTS_ARRAY_FORM", "Events are an array; native 3.8.99 uses an object.", {});
    entries = rawEvents.map((raw, index) => [raw?.name ?? `event[${index}]`, raw]);
  } else if (rawEvents && typeof rawEvents === "object") {
    entries = Object.entries(rawEvents);
  } else {
    diagnostics.error("SKELETON_EVENTS_INVALID", "Events must be an object.", {});
    return { events, eventByName };
  }
  const known = new Set(["int", "float", "string", "audio"]);
  entries.forEach(([name, raw], index) => {
    if (eventByName.has(name)) {
      diagnostics.error("SKELETON_EVENT_DUPLICATE", `Duplicate event "${name}".`, { event: name });
      return;
    }
    const value = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
    const extras = {};
    for (const key of Object.keys(value)) {
      if (known.has(key)) diagnostics.field("event", key, "supported", { event: name });
      else { extras[key] = value[key]; diagnostics.field("event", key, "unresolved", { event: name }); }
    }
    const event = {
      index,
      name,
      int: integerNumber(value.int, 0, diagnostics, { event: name }, "SKELETON_EVENT_NUMBER_INVALID"),
      float: finiteNumber(value.float, 0, diagnostics, { event: name }, "SKELETON_EVENT_NUMBER_INVALID"),
      string: value.string ?? "",
      audio: value.audio ?? null,
      extras,
    };
    events.push(event);
    eventByName.set(name, event);
  });
  return { events, eventByName };
}

export function parseSkeletonJson(input) {
  const data = typeof input === "string" ? JSON.parse(input) : input;
  if (!data || typeof data !== "object" || Array.isArray(data)) throw new TypeError("Skeleton JSON must be an object.");
  const diagnostics = createDiagnostics();
  for (const key of Object.keys(data)) diagnostics.field("top", key, KNOWN_TOP_LEVEL.has(key) ? "supported" : "unresolved");

  const meta = parseMetadata(data.skeleton, diagnostics);
  const { bones, boneIndexByName } = parseBones(data.bones, diagnostics);
  const { slots, slotIndexByName } = parseSlots(data.slots, boneIndexByName, diagnostics);
  const constraints = parseConstraints(data, { boneIndexByName, slotIndexByName }, diagnostics);

  const constraintMaps = {
    transform: new Map(constraints.transform.map((entry) => [entry.name, entry])),
    path: new Map(constraints.path.map((entry) => [entry.name, entry])),
    ik: new Map(constraints.ik.map((entry) => [entry.name, entry])),
    physics: new Map(constraints.physics.map((entry) => [entry.name, entry])),
  };
  const { skins, skinByName } = parseSkins(data.skins, { boneCount: bones.length, slotIndexByName, constraintMaps }, diagnostics);
  validateLinkedMeshes(skins, diagnostics);
  validateSlotAttachments(slots, skins, diagnostics);
  validateClippingEnds(skins, slotIndexByName, diagnostics);
  validatePathTargets(constraints.path, slots, skins, diagnostics);

  const { events, eventByName } = parseEvents(data.events, diagnostics);

  const attachmentLookup = (skinName, slotName, attachmentName) => {
    const skin = skinByName.get(skinName) || skinByName.get("default");
    return skin?.attachments?.[slotName]?.[attachmentName] ?? null;
  };

  const { animations, animationByName } = parseAnimations(data.animations, {
    bones,
    boneIndexByName,
    slotIndexByName,
    skinByName,
    eventByName,
    pathConstraintByName: constraintMaps.path,
    ikConstraintByName: constraintMaps.ik,
    transformConstraintByName: constraintMaps.transform,
    attachmentLookup,
  }, diagnostics);

  return {
    meta,
    bones,
    boneIndexByName,
    slots,
    slotIndexByName,
    skins,
    skinByName,
    events,
    eventByName,
    constraints,
    animations,
    animationByName,
    attachmentLookup,
    diagnostics: diagnostics.entries,
    fieldReport: diagnostics.fieldReport(),
    summary: diagnostics.counts(),
    ok: !diagnostics.hasErrors(),
  };
}