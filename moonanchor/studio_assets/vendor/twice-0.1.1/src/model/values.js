export const CURVE_DEFAULTS = Object.freeze({ c2: 0, c3: 1, c4: 1 });

export function finiteNumber(value, fallback, diagnostics, context, code) {
  if (value === undefined || value === null) return fallback;
  const number = Number(value);
  if (!Number.isFinite(number)) {
    diagnostics.error(code, `Expected a finite number, got "${value}".`, context);
    return fallback;
  }
  return number;
}

export function integerNumber(value, fallback, diagnostics, context, code) {
  const number = finiteNumber(value, fallback, diagnostics, context, code);
  if (!Number.isInteger(number)) {
    diagnostics.error(code, `Expected an integer, got "${value}".`, context);
    return fallback;
  }
  return number;
}

export function numberArray(value, count, diagnostics, context, code) {
  if (!Array.isArray(value) || value.length !== count || value.some((entry) => !Number.isFinite(entry))) {
    diagnostics.error(code, `Expected ${count} finite numbers, got "${JSON.stringify(value)}".`, context);
    return null;
  }
  return value.slice();
}

export function parseColor(value, diagnostics, context) {
  if (value === undefined || value === null) return null;
  const hex = String(value).trim();
  if (!/^[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$/.test(hex)) {
    diagnostics.error("SKELETON_COLOR_INVALID", `Invalid color "${value}".`, context);
    return null;
  }
  const full = (hex.length === 6 ? `${hex}ff` : hex).toLowerCase();
  return {
    hex: full,
    r: parseInt(full.slice(0, 2), 16) / 255,
    g: parseInt(full.slice(2, 4), 16) / 255,
    b: parseInt(full.slice(4, 6), 16) / 255,
    a: parseInt(full.slice(6, 8), 16) / 255,
  };
}

export function parseCurve(frame, diagnostics, context) {
  if (frame.curve === undefined || frame.curve === null) return { type: "linear" };
  if (frame.curve === "stepped") return { type: "stepped" };
  if (Array.isArray(frame.curve)) {
    if (frame.curve.length !== 4 || frame.curve.some((entry) => !Number.isFinite(entry))) {
      diagnostics.error("SKELETON_CURVE_INVALID", "Bezier curve must contain four finite numbers.", context);
      return { type: "linear" };
    }
    return { type: "bezier", points: frame.curve.slice() };
  }
  const cx1 = Number(frame.curve);
  if (!Number.isFinite(cx1)) {
    diagnostics.error("SKELETON_CURVE_INVALID", `Invalid curve value "${frame.curve}".`, context);
    return { type: "linear" };
  }
  const cy1 = finiteNumber(frame.c2, CURVE_DEFAULTS.c2, diagnostics, context, "SKELETON_CURVE_INVALID");
  const cx2 = finiteNumber(frame.c3, CURVE_DEFAULTS.c3, diagnostics, context, "SKELETON_CURVE_INVALID");
  const cy2 = finiteNumber(frame.c4, CURVE_DEFAULTS.c4, diagnostics, context, "SKELETON_CURVE_INVALID");
  return { type: "bezier", points: [cx1, cy1, cx2, cy2] };
}

function parseWeightedCore(raw, expectedCount, boneCount) {
  const vertices = [];
  const errors = [];
  const weightSums = [];
  let cursor = 0;
  let failed = false;
  while (cursor < raw.length && (expectedCount === null || vertices.length < expectedCount)) {
    const influenceCount = raw[cursor];
    cursor += 1;
    if (!Number.isInteger(influenceCount) || influenceCount < 0) {
      errors.push(`invalid bone count at vertex ${vertices.length}`);
      failed = true;
      break;
    }
    const bones = [];
    for (let i = 0; i < influenceCount; i += 1) {
      if (cursor + 4 > raw.length) {
        errors.push(`truncated influence at vertex ${vertices.length}`);
        failed = true;
        break;
      }
      const boneIndex = raw[cursor];
      const x = raw[cursor + 1];
      const y = raw[cursor + 2];
      const weight = raw[cursor + 3];
      cursor += 4;
      if (!Number.isInteger(boneIndex) || boneIndex < 0 || boneIndex >= boneCount) {
        errors.push(`bone index ${boneIndex} out of range at vertex ${vertices.length}`);
        failed = true;
        break;
      }
      if (![x, y, weight].every(Number.isFinite) || weight < 0) {
        errors.push(`invalid influence at vertex ${vertices.length}`);
        failed = true;
        break;
      }
      bones.push({ boneIndex, x, y, weight });
    }
    if (failed) break;
    vertices.push({ bones });
    weightSums.push(bones.reduce((sum, bone) => sum + bone.weight, 0));
  }
  if (failed) return { ok: false, errors, vertices, weightSums };
  if (expectedCount !== null && vertices.length !== expectedCount) errors.push(`expected ${expectedCount} vertices, got ${vertices.length}`);
  if (cursor !== raw.length) errors.push(`trailing vertex data (${raw.length - cursor} values)`);
  return { ok: errors.length === 0, errors, vertices, weightSums };
}

/**
 * Parse native 3.8 vertex data. Unweighted data is x,y pairs. Weighted data is
 * a bone count followed by (bone index, x, y, weight) per influence.
 */
export function parseVertexData(raw, { vertexCount = null, boneCount, label }, diagnostics) {
  const context = { attachment: label };
  if (!Array.isArray(raw)) {
    diagnostics.error("SKELETON_VERTEX_DATA_INVALID", `Vertex data for ${label} is not an array.`, context);
    return null;
  }
  if (!raw.every(Number.isFinite)) {
    diagnostics.error("SKELETON_VERTEX_DATA_INVALID", `Vertex data for ${label} contains non-finite values.`, context);
    return null;
  }
  if (vertexCount !== null && raw.length === vertexCount * 2) {
    return {
      weighted: false,
      vertexCount,
      deformLength: vertexCount * 2,
      vertices: Array.from({ length: vertexCount }, (_, index) => ({ x: raw[index * 2], y: raw[index * 2 + 1] })),
    };
  }
  const weighted = parseWeightedCore(raw, vertexCount, boneCount);
  if (weighted.ok) {
    weighted.weightSums.forEach((sum, index) => {
      if (Math.abs(sum - 1) > 1e-4) {
        diagnostics.warning("SKELETON_VERTEX_WEIGHT_SUM", `Vertex ${index} weights sum to ${sum} in ${label}.`, context);
      }
    });
    return {
      weighted: true,
      vertexCount: weighted.vertices.length,
      deformLength: weighted.vertices.reduce((sum, vertex) => sum + vertex.bones.length, 0) * 2,
      vertices: weighted.vertices,
    };
  }
  if (vertexCount === null && raw.length % 2 === 0) {
    return {
      weighted: false,
      vertexCount: raw.length / 2,
      deformLength: raw.length,
      vertices: Array.from({ length: raw.length / 2 }, (_, index) => ({ x: raw[index * 2], y: raw[index * 2 + 1] })),
    };
  }
  diagnostics.error("SKELETON_VERTEX_DATA_INVALID", `Vertex data for ${label} is malformed: ${weighted.errors.join("; ")}.`, context);
  return null;
}

export function validateTriangles(triangles, vertexCount, diagnostics, context) {
  if (!Array.isArray(triangles)) {
    diagnostics.error("SKELETON_TRIANGLES_INVALID", "Triangles must be an array.", context);
    return [];
  }
  if (triangles.length % 3 !== 0) {
    diagnostics.error("SKELETON_TRIANGLES_INVALID", "Triangle index count must be a multiple of three.", context);
  }
  let invalid = 0;
  const out = [];
  for (const value of triangles) {
    if (!Number.isInteger(value) || value < 0 || (vertexCount !== null && value >= vertexCount)) {
      invalid += 1;
      continue;
    }
    out.push(value);
  }
  if (invalid > 0) diagnostics.error("SKELETON_TRIANGLES_INVALID", `${invalid} triangle indices are out of range.`, context);
  return out;
}