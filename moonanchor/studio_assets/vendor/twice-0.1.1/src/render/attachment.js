import { DEG_TO_RAD } from "../math/angles.js";
import { apply } from "../math/affine.js";
import { regionCornersToPageUv, regionUvToPageUv } from "../atlas/uv.js";
import { sampleAttachmentDeform } from "../geometry/deform.js";
import { resolveLinkedMeshGeometry } from "../geometry/linked-mesh.js";
import { computeVertexPositions } from "../geometry/vertices.js";
import { colorToRgba, multiplyRgba, WHITE } from "./color.js";
import { RENDER_CODES } from "./diagnostics.js";

const REGION_TRIANGLES = [0, 1, 2, 2, 3, 0];

/** Deterministic atlas region lookup; ambiguous names pick the first page/index. */
export function findAtlasRegion(atlas, name, index = null) {
  const candidates = atlas?.regionsByName?.get(name) || [];
  if (candidates.length === 0) return null;
  if (index !== null && index !== undefined) return candidates.find((region) => region.index === index) ?? candidates[0];
  const sorted = candidates.slice().sort((a, b) => a.pageIndex - b.pageIndex || a.index - b.index);
  return sorted[0];
}

export function regionCandidateCount(atlas, name) {
  return atlas?.regionsByName?.get(name)?.length || 0;
}

/** Search every slot of a skin for an attachment by name (then by key). */
export function findAttachmentInSkin(skin, name) {
  if (!skin) return null;
  let byKey = null;
  for (const attachments of Object.values(skin.attachments)) {
    for (const attachment of Object.values(attachments)) {
      if (attachment.name === name) return attachment;
      if (!byKey && attachment.key === name) byKey = attachment;
    }
  }
  return byKey;
}

function regionFor(atlas, attachment, diagnostics) {
  const regionName = attachment.path || attachment.name;
  const index = Number.isInteger(attachment.extras?.index) ? attachment.extras.index : null;
  const region = findAtlasRegion(atlas, regionName, index);
  if (!region) {
    diagnostics.error(RENDER_CODES.REGION_MISSING, `No atlas region "${regionName}" for attachment "${attachment.name}".`, { attachment: attachment.name, region: regionName });
    return null;
  }
  if (regionCandidateCount(atlas, regionName) > 1 && index === null) {
    diagnostics.warning(RENDER_CODES.REGION_AMBIGUOUS, `Atlas region "${regionName}" is ambiguous; picked page ${region.page}.`, { attachment: attachment.name, region: regionName });
  }
  return region;
}

function attachmentColors(attachment, slotColor, slotDark) {
  const attachmentColor = colorToRgba(attachment.color, WHITE);
  return {
    light: multiplyRgba(slotColor, attachmentColor),
    dark: slotDark ? multiplyRgba(colorToRgba(slotDark), attachmentColor) : null,
    attachmentColor,
  };
}

/**
 * Build world geometry for one drawable attachment.
 * Returns { kind: "drawable", ... } | { kind: "clip", polygon } | { kind: "skip", reason }.
 */
export function buildAttachmentGeometry({
  skeleton,
  pose,
  attachment,
  atlas,
  slotBoneIndex,
  slotColor,
  slotDark = null,
  animation = null,
  time = 0,
  skinName = "default",
  textureVOrigin = "top-left",
  diagnostics,
}) {
  const { light, dark } = attachmentColors(attachment, slotColor, slotDark);
  if (dark) {
    diagnostics.info(RENDER_CODES.TINT_BLACK_APPROXIMATED, `Attachment "${attachment.name}" uses tint black; the two-color formula is an independent derivation, not verified parity.`, { attachment: attachment.name });
  }
  const base = { attachment, slotColor: light, dark, region: null, pageIndex: null, pageName: null, positions: null, uvs: null, triangles: null, vertexCount: 0 };

  if (attachment.type === "region") {
    const region = regionFor(atlas, attachment, diagnostics);
    if (!region) return { kind: "error", reason: "region-missing", attachment };
    const width = attachment.width;
    const height = attachment.height;
    const scaleX = attachment.scaleX ?? 1;
    const scaleY = attachment.scaleY ?? 1;
    const radians = (attachment.rotation || 0) * DEG_TO_RAD;
    const cos = Math.cos(radians);
    const sin = Math.sin(radians);
    const corners = [
      [-width / 2, -height / 2],
      [width / 2, -height / 2],
      [width / 2, height / 2],
      [-width / 2, height / 2],
    ];
    const transform = pose.world[slotBoneIndex];
    const positions = new Float64Array(8);
    corners.forEach(([cx, cy], index) => {
      const localX = attachment.x + cx * scaleX * cos - cy * scaleY * sin;
      const localY = attachment.y + cx * scaleX * sin + cy * scaleY * cos;
      positions[index * 2] = transform.a * localX + transform.b * localY + transform.tx;
      positions[index * 2 + 1] = transform.c * localX + transform.d * localY + transform.ty;
    });
    const uvCorners = regionCornersToPageUv(region, { textureVOrigin });
    const uvs = new Float64Array(8);
    uvCorners.forEach((corner, index) => {
      uvs[index * 2] = corner.u;
      uvs[index * 2 + 1] = corner.v;
    });
    return {
      ...base,
      kind: "drawable",
      attachmentType: "region",
      region,
      pageIndex: region.pageIndex,
      pageName: region.page,
      positions,
      uvs,
      triangles: REGION_TRIANGLES,
      vertexCount: 4,
    };
  }

  if (attachment.type === "mesh" || attachment.type === "linkedmesh") {
    let geometry = attachment;
    let region = regionFor(atlas, attachment, diagnostics);
    if (attachment.type === "linkedmesh") {
      const resolved = resolveLinkedMeshGeometry({
        attachment,
        findAttachment: (skin, name) => findAttachmentInSkin(skeleton.skinByName.get(skin), name),
      });
      for (const diagnostic of resolved.diagnostics) {
        diagnostics.error(RENDER_CODES.LINKED_MESH_INVALID, diagnostic.message, { attachment: attachment.name });
      }
      if (!resolved.geometry) return { kind: "error", reason: "linked-mesh-invalid", attachment };
      geometry = resolved.geometry;
      if (!region && resolved.geometry.source) {
        const [, parentSlot, parentKey] = resolved.geometry.source.split(":");
        const parentSkin = skeleton.skinByName.get(attachment.parentSkin || attachment.skin || skinName);
        const parentAttachment = parentSkin?.attachments?.[parentSlot]?.[parentKey] ?? null;
        if (parentAttachment) region = regionFor(atlas, parentAttachment, diagnostics);
      }
      if (!region) return { kind: "error", reason: "region-missing", attachment };
    } else if (!region) {
      return { kind: "error", reason: "region-missing", attachment };
    }
    if (!Array.isArray(geometry.vertices) || !Array.isArray(geometry.triangles)) {
      diagnostics.error(RENDER_CODES.MESH_GEOMETRY_INVALID, `Mesh "${attachment.name}" has no vertices or triangles.`, { attachment: attachment.name });
      return { kind: "error", reason: "geometry-invalid", attachment };
    }
    const deform = sampleAttachmentDeform({ animation, skinName, slotName: attachment.slot, attachment, time });
    if (deform.source !== "none" && !Array.isArray(deform.offsets)) {
      diagnostics.warning(RENDER_CODES.DEFORM_INVALID, `Deform timeline for "${attachment.name}" is invalid.`, { attachment: attachment.name });
    }
    const vertexResult = computeVertexPositions({
      vertices: geometry.vertices,
      weighted: geometry.weighted,
      worldTransforms: pose.world,
      slotBoneIndex,
      deformOffsets: deform.offsets ?? [],
    });
    for (const diagnostic of vertexResult.diagnostics) {
      diagnostics.report(diagnostic.severity === "error" ? "error" : "warning", RENDER_CODES.VERTEX_DATA_INVALID, diagnostic.message, { attachment: attachment.name });
    }
    const vertexCount = geometry.vertices.length;
    const uvs = new Float64Array(vertexCount * 2);
    const sourceUvs = geometry.uvs ?? [];
    for (let vertex = 0; vertex < vertexCount; vertex += 1) {
      const u = sourceUvs[vertex * 2] ?? 0;
      // Native attachment UVs are stored top-down: v is measured from the top
      // edge of the original region image. The atlas mapping model is
      // bottom-up, so convert before mapping. Validated against the reference
      // viewer for 0/90/180/270 rotated regions.
      const v = 1 - (sourceUvs[vertex * 2 + 1] ?? 0);
      const mapped = regionUvToPageUv(region, u, v, { textureVOrigin });
      uvs[vertex * 2] = mapped.u;
      uvs[vertex * 2 + 1] = mapped.v;
    }
    return {
      ...base,
      kind: "drawable",
      attachmentType: attachment.type,
      region,
      pageIndex: region.pageIndex,
      pageName: region.page,
      positions: vertexResult.positions,
      uvs,
      triangles: geometry.triangles,
      vertexCount,
      deformSource: deform.source,
      linkedSource: attachment.type === "linkedmesh" ? geometry.source : null,
    };
  }

  if (attachment.type === "clipping") {
    const deform = sampleAttachmentDeform({ animation, skinName, slotName: attachment.slot, attachment, time });
    const vertexResult = computeVertexPositions({
      vertices: attachment.vertices ?? [],
      weighted: attachment.weighted,
      worldTransforms: pose.world,
      slotBoneIndex,
      deformOffsets: deform.offsets ?? [],
    });
    const polygon = vertexResult.positions;
    if (polygon.length < 6) {
      diagnostics.error(RENDER_CODES.CLIP_POLYGON_INVALID, `Clipping "${attachment.name}" has fewer than three vertices.`, { attachment: attachment.name });
      return { kind: "error", reason: "clip-invalid", attachment };
    }
    return { ...base, kind: "clip", attachmentType: "clipping", polygon };
  }

  if (attachment.type === "path" || attachment.type === "boundingbox" || attachment.type === "point") {
    return { kind: "skip", reason: attachment.type, attachment };
  }

  diagnostics.warning(RENDER_CODES.ATTACHMENT_UNSUPPORTED, `Attachment type "${attachment.type}" is not renderable.`, { attachment: attachment.name });
  return { kind: "skip", reason: "unsupported", attachment };
}