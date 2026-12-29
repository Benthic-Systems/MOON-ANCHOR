import { pushError } from "./common.js";

/**
 * Resolve a linked mesh's inherited geometry by following its parent chain.
 * `findAttachment(skinName, attachmentKey)` must search all slots of a skin.
 * The linked mesh keeps its own slot, name and path; only geometry is inherited.
 */
export function resolveLinkedMeshGeometry({ attachment, findAttachment }) {
  const diagnostics = [];
  const chain = [];
  if (!attachment) {
    pushError(diagnostics, "GEOMETRY_LINKED_MESH_MISSING", "Attachment is missing.");
    return { geometry: null, chain, diagnostics };
  }
  if (attachment.type !== "linkedmesh") {
    return {
      geometry: {
        uvs: attachment.uvs ?? null,
        triangles: attachment.triangles ?? null,
        vertices: attachment.vertices ?? null,
        weighted: attachment.weighted ?? null,
        deformLength: attachment.deformLength ?? null,
        source: `${attachment.skin}:${attachment.slot}:${attachment.key}`,
      },
      chain,
      diagnostics,
    };
  }
  const seen = new Set();
  let current = attachment;
  while (current && current.type === "linkedmesh") {
    const key = `${current.skin}:${current.slot}:${current.key}`;
    if (seen.has(key)) {
      pushError(diagnostics, "GEOMETRY_LINKED_MESH_CYCLE", "Linked mesh parent chain contains a cycle.", { attachment: key });
      return { geometry: null, chain, diagnostics };
    }
    seen.add(key);
    const parentSkin = current.parentSkin || current.skin;
    const parent = findAttachment(parentSkin, current.parent);
    if (!parent) {
      pushError(diagnostics, "GEOMETRY_LINKED_MESH_PARENT_MISSING", `Linked mesh parent "${current.parent}" was not found in skin "${parentSkin}".`, { attachment: key });
      return { geometry: null, chain, diagnostics };
    }
    chain.push(`${parentSkin}:${parent.slot}:${parent.key}`);
    current = parent;
  }
  if (!current || current.type !== "mesh") {
    pushError(diagnostics, "GEOMETRY_LINKED_MESH_PARENT_TYPE", "Linked mesh does not resolve to a mesh.", { attachment: `${attachment.skin}:${attachment.slot}:${attachment.key}` });
    return { geometry: null, chain, diagnostics };
  }
  return {
    geometry: {
      uvs: current.uvs,
      triangles: current.triangles,
      vertices: current.vertices,
      weighted: current.weighted,
      deformLength: current.deformLength,
      source: `${current.skin}:${current.slot}:${current.key}`,
    },
    chain,
    diagnostics,
  };
}