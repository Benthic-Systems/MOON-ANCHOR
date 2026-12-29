import { pushError, pushWarning } from "./common.js";

/**
 * Transform parsed attachment vertices to world space.
 * Weighted vertices use bone matrices per influence; unweighted vertices use
 * the slot bone. Deform offsets follow the native per-influence order for
 * weighted vertices and per-vertex order for unweighted vertices. Missing
 * trailing offsets are zero.
 */
export function computeVertexPositions({ vertices, weighted, worldTransforms, slotBoneIndex = null, deformOffsets = [] }) {
  const diagnostics = [];
  const offsets = Array.isArray(deformOffsets) ? deformOffsets : [];
  if (!Array.isArray(vertices)) {
    pushError(diagnostics, "GEOMETRY_VERTICES_INVALID", "Vertices must be an array.");
    return { positions: new Float64Array(0), diagnostics };
  }
  if (!Array.isArray(worldTransforms)) {
    pushError(diagnostics, "GEOMETRY_WORLD_TRANSFORMS_INVALID", "World transforms must be an array.");
    return { positions: new Float64Array(0), diagnostics };
  }
  const positions = new Float64Array(vertices.length * 2);
  const reported = new Set();
  const reportOnce = (key, severity, code, message, context = {}) => {
    if (reported.has(key)) return;
    reported.add(key);
    if (severity === "error") pushError(diagnostics, code, message, context);
    else pushWarning(diagnostics, code, message, context);
  };

  if (!weighted) {
    const transform = slotBoneIndex !== null && slotBoneIndex !== undefined ? worldTransforms[slotBoneIndex] : null;
    if (!transform) reportOnce("slot-bone", "error", "GEOMETRY_SLOT_BONE_INVALID", "Unweighted vertices require a valid slot bone transform.", { slotBoneIndex });
    vertices.forEach((vertex, index) => {
      const ox = offsets[index * 2] ?? 0;
      const oy = offsets[index * 2 + 1] ?? 0;
      if (!Number.isFinite(ox) || !Number.isFinite(oy)) reportOnce("offset-finite", "warning", "GEOMETRY_DEFORM_OFFSET_INVALID", "Deform offsets contain non-finite values.", { vertex: index });
      const x = (vertex?.x ?? 0) + ox;
      const y = (vertex?.y ?? 0) + oy;
      if (transform) {
        positions[index * 2] = transform.a * x + transform.b * y + transform.tx;
        positions[index * 2 + 1] = transform.c * x + transform.d * y + transform.ty;
      } else {
        positions[index * 2] = x;
        positions[index * 2 + 1] = y;
      }
    });
    if (offsets.length > vertices.length * 2) reportOnce("offset-excess", "warning", "GEOMETRY_DEFORM_OFFSET_EXCESS", "Deform offsets exceed the unweighted vertex count.", { expected: vertices.length * 2, actual: offsets.length });
    return { positions, diagnostics };
  }

  let cursor = 0;
  vertices.forEach((vertex, index) => {
    let x = 0;
    let y = 0;
    for (const influence of vertex?.bones ?? []) {
      const ox = offsets[cursor] ?? 0;
      const oy = offsets[cursor + 1] ?? 0;
      cursor += 2;
      if (!Number.isFinite(ox) || !Number.isFinite(oy)) reportOnce("offset-finite", "warning", "GEOMETRY_DEFORM_OFFSET_INVALID", "Deform offsets contain non-finite values.", { vertex: index });
      const transform = worldTransforms[influence.boneIndex];
      if (!transform) {
        reportOnce(`bone-${influence.boneIndex}`, "error", "GEOMETRY_BONE_TRANSFORM_MISSING", `No world transform for bone index ${influence.boneIndex}.`, { boneIndex: influence.boneIndex });
        continue;
      }
      const localX = influence.x + ox;
      const localY = influence.y + oy;
      x += (transform.a * localX + transform.b * localY + transform.tx) * influence.weight;
      y += (transform.c * localX + transform.d * localY + transform.ty) * influence.weight;
    }
    positions[index * 2] = x;
    positions[index * 2 + 1] = y;
  });
  if (offsets.length > cursor) reportOnce("offset-excess", "warning", "GEOMETRY_DEFORM_OFFSET_EXCESS", "Deform offsets exceed the weighted influence count.", { expected: cursor, actual: offsets.length });
  return { positions, diagnostics };
}