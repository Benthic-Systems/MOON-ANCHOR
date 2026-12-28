import { finiteNumber, integerNumber } from "./values.js";

const CONSTRAINT_TYPES = ["transform", "path", "ik", "physics"];

const KNOWN_KEYS = {
  transform: new Set(["name", "order", "bones", "target", "skin", "rotation", "x", "y", "scaleX", "scaleY", "shearY", "rotateMix", "translateMix", "scaleMix", "shearMix", "local", "relative"]),
  path: new Set(["name", "order", "bones", "target", "skin", "positionMode", "spacingMode", "rotateMode", "rotation", "position", "spacing", "rotateMix", "translateMix"]),
  ik: new Set(["name", "order", "bones", "target", "skin", "mix", "bendPositive", "compress", "stretch", "softness"]),
  physics: new Set(["name", "order", "bones", "target", "skin"]),
};

function normalizeMode(value, allowed, fallback, diagnostics, context, code) {
  if (value === undefined || value === null) return fallback;
  const text = String(value);
  const match = allowed.find((entry) => entry.toLowerCase() === text.toLowerCase());
  if (!match) {
    diagnostics.error(code, `Unsupported mode "${value}".`, context);
    return fallback;
  }
  return match;
}

export function parseConstraints(data, { boneIndexByName, slotIndexByName }, diagnostics) {
  const result = { transform: [], path: [], ik: [], physics: [], ordered: [] };
  const names = new Map();
  let sequence = 0;

  for (const type of CONSTRAINT_TYPES) {
    if (data[type] === undefined) continue;
    if (!Array.isArray(data[type])) {
      diagnostics.error("SKELETON_CONSTRAINT_ARRAY_INVALID", `Constraint section "${type}" must be an array.`, { constraintType: type });
      continue;
    }
    data[type].forEach((raw, index) => {
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
        diagnostics.error("SKELETON_CONSTRAINT_INVALID", `Constraint ${type}[${index}] is not an object.`, { constraintType: type });
        return;
      }
      const name = typeof raw.name === "string" && raw.name !== "" ? raw.name : `${type}[${index}]`;
      const context = { constraintType: type, constraint: name };
      const known = KNOWN_KEYS[type];
      const extras = {};
      for (const key of Object.keys(raw)) {
        if (known && known.has(key)) diagnostics.field(`constraint.${type}`, key, "supported");
        else {
          extras[key] = raw[key];
          diagnostics.field(`constraint.${type}`, key, "unresolved");
        }
      }
      const bones = Array.isArray(raw.bones) ? raw.bones.filter((entry) => typeof entry === "string") : [];
      if (!Array.isArray(raw.bones)) diagnostics.error("SKELETON_CONSTRAINT_BONES_INVALID", `Constraint "${name}" has no bones array.`, context);
      const boneIndices = bones.map((boneName) => {
        const boneIndex = boneIndexByName.get(boneName);
        if (boneIndex === undefined) diagnostics.error("SKELETON_CONSTRAINT_BONE_UNKNOWN", `Constraint "${name}" references unknown bone "${boneName}".`, context);
        return boneIndex ?? null;
      });
      const targetName = raw.target ?? null;
      const targetIndex = targetName === null
        ? null
        : (type === "path" ? slotIndexByName.get(targetName) : boneIndexByName.get(targetName));
      if (targetName !== null && targetIndex === undefined) {
        diagnostics.error("SKELETON_CONSTRAINT_TARGET_UNKNOWN", `Constraint "${name}" references unknown target "${targetName}".`, context);
      }
      const order = integerNumber(raw.order, 0, diagnostics, context, "SKELETON_CONSTRAINT_ORDER_INVALID");
      const constraint = {
        type,
        index,
        sequence,
        name,
        order,
        bones,
        boneIndices,
        target: targetName,
        targetIndex: targetIndex ?? null,
        skin: Boolean(raw.skin),
        extras,
      };
      sequence += 1;

      if (type === "transform") {
        constraint.rotation = finiteNumber(raw.rotation, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.x = finiteNumber(raw.x, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.y = finiteNumber(raw.y, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.scaleX = finiteNumber(raw.scaleX, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.scaleY = finiteNumber(raw.scaleY, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.shearY = finiteNumber(raw.shearY, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.rotateMix = finiteNumber(raw.rotateMix, 1, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.translateMix = finiteNumber(raw.translateMix, 1, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.scaleMix = finiteNumber(raw.scaleMix, 1, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.shearMix = finiteNumber(raw.shearMix, 1, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.local = Boolean(raw.local);
        constraint.relative = Boolean(raw.relative);
      } else if (type === "path") {
        constraint.positionMode = normalizeMode(raw.positionMode, ["fixed", "percent"], "percent", diagnostics, context, "SKELETON_CONSTRAINT_MODE_INVALID");
        constraint.spacingMode = normalizeMode(raw.spacingMode, ["length", "fixed", "percent", "proportional"], "length", diagnostics, context, "SKELETON_CONSTRAINT_MODE_INVALID");
        constraint.rotateMode = normalizeMode(raw.rotateMode, ["tangent", "chain", "chainScale"], "tangent", diagnostics, context, "SKELETON_CONSTRAINT_MODE_INVALID");
        constraint.rotation = finiteNumber(raw.rotation, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.position = finiteNumber(raw.position, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.spacing = finiteNumber(raw.spacing, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.rotateMix = finiteNumber(raw.rotateMix, 1, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.translateMix = finiteNumber(raw.translateMix, 1, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
      } else if (type === "ik") {
        constraint.mix = finiteNumber(raw.mix, 1, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
        constraint.bendPositive = raw.bendPositive === undefined ? true : Boolean(raw.bendPositive);
        constraint.compress = Boolean(raw.compress);
        constraint.stretch = Boolean(raw.stretch);
        constraint.softness = finiteNumber(raw.softness, 0, diagnostics, context, "SKELETON_CONSTRAINT_NUMBER_INVALID");
      } else if (type === "physics") {
        constraint.unsupported = true;
        diagnostics.once("warning", "SKELETON_CONSTRAINT_UNSUPPORTED", `Physics constraint "${name}" is preserved but not supported in the MVP.`, context, `physics:${name}`);
      }

      const list = names.get(type) || new Map();
      if (list.has(name)) diagnostics.error("SKELETON_CONSTRAINT_DUPLICATE", `Duplicate ${type} constraint "${name}".`, context);
      list.set(name, constraint);
      names.set(type, list);
      result[type].push(constraint);
      result.ordered.push(constraint);
    });
  }

  result.ordered.sort((a, b) => a.order - b.order || a.sequence - b.sequence);
  return result;
}