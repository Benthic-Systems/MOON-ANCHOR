import { finiteNumber, integerNumber, parseColor, parseVertexData, validateTriangles } from "./values.js";

const COMMON = ["type", "name", "path", "color"];

const TYPE_KEYS = {
  region: new Set([...COMMON, "x", "y", "rotation", "scaleX", "scaleY", "width", "height"]),
  mesh: new Set([...COMMON, "uvs", "triangles", "vertices", "hull", "edges", "width", "height"]),
  linkedmesh: new Set([...COMMON, "parent", "skin", "width", "height"]),
  clipping: new Set([...COMMON, "end", "vertexCount", "vertices"]),
  path: new Set([...COMMON, "closed", "constantSpeed", "vertexCount", "vertices", "lengths"]),
  boundingbox: new Set([...COMMON, "vertices"]),
  point: new Set([...COMMON, "x", "y", "rotation"]),
};

export const ATTACHMENT_COLOR_DEFAULTS = Object.freeze({
  region: "ffffffff",
  mesh: "ffffffff",
  linkedmesh: "ffffffff",
  clipping: "ffffffff",
  path: "ff7f00ff",
  boundingbox: "ffffffff",
  point: "ffffffff",
});

export function attachmentColor(attachment) {
  if (!attachment) return null;
  return attachment.color || ATTACHMENT_COLOR_DEFAULTS[attachment.type] || "ffffffff";
}

function collectExtras(raw, known, diagnostics, scope, context) {
  const extras = {};
  for (const key of Object.keys(raw)) {
    if (known.has(key)) diagnostics.field(scope, key, "supported");
    else {
      extras[key] = raw[key];
      diagnostics.field(scope, key, "unresolved");
    }
  }
  return extras;
}

export function parseAttachment(raw, context, diagnostics) {
  const { keyName, slotName, slotIndex, skinName, boneCount } = context;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    diagnostics.error("SKELETON_ATTACHMENT_INVALID", `Attachment "${keyName}" is not an object.`, { slot: slotName, skin: skinName });
    return null;
  }
  const type = typeof raw.type === "string" ? raw.type : "region";
  const name = typeof raw.name === "string" && raw.name !== "" ? raw.name : keyName;
  const path = typeof raw.path === "string" && raw.path !== "" ? raw.path : name;
  const known = TYPE_KEYS[type] || new Set(COMMON);
  const extras = collectExtras(raw, known, diagnostics, `attachment.${type}`, { attachment: name, slot: slotName, skin: skinName });
  const base = {
    type,
    key: keyName,
    name,
    path,
    slot: slotName,
    slotIndex,
    skin: skinName,
    color: parseColor(raw.color, diagnostics, { attachment: name, slot: slotName, skin: skinName }),
    extras,
  };

  if (type === "region") {
    if (raw.width === undefined || raw.height === undefined) {
      diagnostics.warning("SKELETON_ATTACHMENT_SIZE_MISSING", `Region "${name}" has no width/height.`, { attachment: name });
    }
    return {
      ...base,
      x: finiteNumber(raw.x, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      y: finiteNumber(raw.y, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      rotation: finiteNumber(raw.rotation, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      scaleX: finiteNumber(raw.scaleX, 1, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      scaleY: finiteNumber(raw.scaleY, 1, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      width: finiteNumber(raw.width, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      height: finiteNumber(raw.height, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
    };
  }

  if (type === "mesh") {
    const uvs = Array.isArray(raw.uvs) ? raw.uvs.slice() : null;
    let vertexCount = null;
    if (!uvs) diagnostics.error("SKELETON_ATTACHMENT_UVS_INVALID", `Mesh "${name}" has no UV array.`, { attachment: name });
    else if (uvs.length % 2 !== 0 || uvs.some((entry) => !Number.isFinite(entry))) {
      diagnostics.error("SKELETON_ATTACHMENT_UVS_INVALID", `Mesh "${name}" has malformed UVs.`, { attachment: name });
    } else vertexCount = uvs.length / 2;
    const vertexData = raw.vertices === undefined
      ? (diagnostics.error("SKELETON_VERTEX_DATA_INVALID", `Mesh "${name}" has no vertex data.`, { attachment: name }), null)
      : parseVertexData(raw.vertices, { vertexCount, boneCount, label: `mesh ${name}` }, diagnostics);
    return {
      ...base,
      uvs,
      vertexCount: vertexData?.vertexCount ?? vertexCount,
      weighted: vertexData?.weighted ?? null,
      deformLength: vertexData?.deformLength ?? null,
      vertices: vertexData?.vertices ?? null,
      rawVertices: raw.vertices ?? null,
      triangles: validateTriangles(raw.triangles, vertexCount, diagnostics, { attachment: name }),
      hull: integerNumber(raw.hull, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      edges: Array.isArray(raw.edges) ? raw.edges.slice() : null,
      width: finiteNumber(raw.width, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      height: finiteNumber(raw.height, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
    };
  }

  if (type === "linkedmesh") {
    if (typeof raw.parent !== "string" || raw.parent === "") {
      diagnostics.error("SKELETON_LINKED_MESH_PARENT_MISSING", `Linked mesh "${name}" has no parent name.`, { attachment: name });
    }
    return {
      ...base,
      parent: raw.parent ?? null,
      parentSkin: raw.skin ?? skinName,
      width: finiteNumber(raw.width, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      height: finiteNumber(raw.height, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      parentChain: [],
    };
  }

  if (type === "clipping") {
    const declared = raw.vertexCount === undefined
      ? null
      : integerNumber(raw.vertexCount, null, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID");
    const vertexData = raw.vertices === undefined
      ? (diagnostics.error("SKELETON_VERTEX_DATA_INVALID", `Clipping "${name}" has no vertex data.`, { attachment: name }), null)
      : parseVertexData(raw.vertices, { vertexCount: declared, boneCount, label: `clipping ${name}` }, diagnostics);
    return {
      ...base,
      end: raw.end ?? null,
      declaredVertexCount: declared,
      vertexCount: vertexData?.vertexCount ?? declared,
      weighted: vertexData?.weighted ?? null,
      deformLength: vertexData?.deformLength ?? null,
      vertices: vertexData?.vertices ?? null,
      rawVertices: raw.vertices ?? null,
    };
  }

  if (type === "path") {
    const declared = raw.vertexCount === undefined
      ? null
      : integerNumber(raw.vertexCount, null, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID");
    const vertexData = raw.vertices === undefined
      ? (diagnostics.error("SKELETON_VERTEX_DATA_INVALID", `Path "${name}" has no vertex data.`, { attachment: name }), null)
      : parseVertexData(raw.vertices, { vertexCount: declared, boneCount, label: `path ${name}` }, diagnostics);
    const vertexCount = vertexData?.vertexCount ?? declared ?? 0;
    const lengths = Array.isArray(raw.lengths) ? raw.lengths.slice() : [];
    if (!Array.isArray(raw.lengths)) diagnostics.error("SKELETON_PATH_LENGTHS_INVALID", `Path "${name}" has no lengths array.`, { attachment: name });
    // Native 3.8.99 RECORD data has one length entry per three path vertices.
    const segments = vertexCount > 0 ? Math.floor(vertexCount / 3) : 0;
    if (lengths.length !== segments) {
      diagnostics.warning("SKELETON_PATH_LENGTHS_MISMATCH", `Path "${name}" has ${lengths.length} lengths for ${segments} segments.`, { attachment: name });
    }
    return {
      ...base,
      closed: Boolean(raw.closed),
      constantSpeed: raw.constantSpeed === undefined ? true : Boolean(raw.constantSpeed),
      declaredVertexCount: declared,
      vertexCount,
      weighted: vertexData?.weighted ?? null,
      deformLength: vertexData?.deformLength ?? null,
      vertices: vertexData?.vertices ?? null,
      rawVertices: raw.vertices ?? null,
      lengths,
    };
  }

  if (type === "boundingbox") {
    const count = Array.isArray(raw.vertices) ? raw.vertices.length / 2 : null;
    const vertexData = count === null
      ? (diagnostics.error("SKELETON_VERTEX_DATA_INVALID", `Bounding box "${name}" has no vertex data.`, { attachment: name }), null)
      : parseVertexData(raw.vertices, { vertexCount: count, boneCount, label: `boundingbox ${name}` }, diagnostics);
    return { ...base, deformLength: vertexData?.deformLength ?? null, vertices: vertexData?.vertices ?? null, rawVertices: raw.vertices ?? null };
  }

  if (type === "point") {
    return {
      ...base,
      x: finiteNumber(raw.x, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      y: finiteNumber(raw.y, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
      rotation: finiteNumber(raw.rotation, 0, diagnostics, { attachment: name }, "SKELETON_ATTACHMENT_NUMBER_INVALID"),
    };
  }

  diagnostics.error("SKELETON_ATTACHMENT_TYPE_UNSUPPORTED", `Attachment type "${type}" is not supported.`, { attachment: name });
  return { ...base, unsupported: true, raw };
}