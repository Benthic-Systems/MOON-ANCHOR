/**
 * Structured render diagnostics with per-code/per-target deduplication.
 * Codes are stable strings so tests and reviewers can assert on them.
 */
export const RENDER_CODES = Object.freeze({
  SKIN_MISSING: "RENDER_SKIN_MISSING",
  ATTACHMENT_MISSING: "RENDER_ATTACHMENT_MISSING",
  ATTACHMENT_UNSUPPORTED: "RENDER_ATTACHMENT_UNSUPPORTED",
  ATTACHMENT_INVALID: "RENDER_ATTACHMENT_INVALID",
  REGION_MISSING: "RENDER_REGION_MISSING",
  REGION_AMBIGUOUS: "RENDER_REGION_AMBIGUOUS",
  PAGE_MISSING: "RENDER_PAGE_MISSING",
  BLEND_UNKNOWN: "RENDER_BLEND_UNKNOWN",
  CLIP_END_MISSING: "RENDER_CLIP_END_MISSING",
  CLIP_INVERSE_UNSUPPORTED: "RENDER_CLIP_INVERSE_UNSUPPORTED",
  CLIP_POLYGON_INVALID: "RENDER_CLIP_POLYGON_INVALID",
  CLIP_END_OCCUPIED: "RENDER_CLIP_END_OCCUPIED",
  DRAW_ORDER_INVALID: "RENDER_DRAW_ORDER_INVALID",
  MESH_GEOMETRY_INVALID: "RENDER_MESH_GEOMETRY_INVALID",
  LINKED_MESH_INVALID: "RENDER_LINKED_MESH_INVALID",
  VERTEX_DATA_INVALID: "RENDER_VERTEX_DATA_INVALID",
  DEFORM_INVALID: "RENDER_DEFORM_INVALID",
  TINT_BLACK_APPROXIMATED: "RENDER_TINT_BLACK_APPROXIMATED",
  TEXTURE_PAGE_DUPLICATE: "RENDER_TEXTURE_PAGE_DUPLICATE",
  RESOURCE_LEAK: "RENDER_RESOURCE_LEAK",
});

export function createRenderDiagnostics({ maxPerCode = 50 } = {}) {
  const entries = [];
  const counts = new Map();
  const keys = new Map();
  const suppressed = new Map();

  function report(severity, code, message, context = {}) {
    counts.set(code, (counts.get(code) || 0) + 1);
    const key = `${code}:${context.attachment ?? context.slot ?? context.clip ?? context.page ?? context.bone ?? ""}`;
    const seen = keys.get(key) || 0;
    keys.set(key, seen + 1);
    if (seen >= maxPerCode) {
      suppressed.set(code, (suppressed.get(code) || 0) + 1);
      return { emitted: false, count: seen + 1 };
    }
    const entry = { severity, code, message, ...context };
    entries.push(entry);
    return { emitted: true, entry };
  }

  return {
    entries,
    report,
    info: (code, message, context) => report("info", code, message, context),
    warning: (code, message, context) => report("warning", code, message, context),
    error: (code, message, context) => report("error", code, message, context),
    countFor(code) {
      return counts.get(code) || 0;
    },
    summary() {
      const byCode = {};
      for (const [code, count] of counts) byCode[code] = count;
      return { total: entries.length, byCode, suppressed: Object.fromEntries(suppressed) };
    },
    hasErrors() {
      return entries.some((entry) => entry.severity === "error");
    },
  };
}