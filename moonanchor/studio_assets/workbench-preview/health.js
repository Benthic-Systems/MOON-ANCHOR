// Read-only checks for the preview's selected in-memory inputs.
import { parseAtlas, parseSkeletonJson } from "@benthic-systems/twice";

export const MAX_VISIBLE_ISSUES = 30;

export function inspectInputs(skeletonJson, atlasText, selectedPages) {
  const issues = [];
  const add = (severity, code, message) => issues.push({ severity, code, message });
  const atlas = parseAtlas(atlasText);
  const skeleton = parseSkeletonJson(skeletonJson);
  for (const issue of atlas.diagnostics) issues.push(issue);
  for (const issue of skeleton.diagnostics) issues.push(issue);
  const names = atlas.pages.map((page) => page.name);
  const selected = new Map(selectedPages.map((page) => [page.name, page]));
  const unsafe = names.some((name) => /[\\/]/.test(name) || name === "." || name === "..");
  if (unsafe) add("error", "PAGE_NAME_UNSAFE", "The atlas must name image pages by filename only.");
  const missing = [...new Set(names.filter((name) => !selected.has(name)))];
  if (missing.length) add("error", "PAGE_NOT_SELECTED", "Missing selected image pages: " + missing.join(", ") + ". Select these pages with the atlas.");
  const extra = [...selected.keys()].filter((name) => !names.includes(name));
  if (extra.length) add("error", "PAGE_NOT_IN_ATLAS", "Select only the images named in the atlas. Extra pages: " + extra.join(", "));
  if (new Set(names).size !== names.length) add("error", "PAGE_DUPLICATE", "Atlas page names must be unique.");
  for (const page of atlas.pages) {
    const dimensions = selected.get(page.name)?.dimensions;
    if (dimensions && (dimensions[0] !== page.width || dimensions[1] !== page.height)) {
      add("error", "PAGE_SIZE_MISMATCH", `Atlas page "${page.name}" declares ${page.width}×${page.height}; selected image is ${dimensions[0]}×${dimensions[1]}. Select the matching image or correct the atlas.`);
    }
  }
  return { names, issues, valid: !issues.some((issue) => issue.severity === "error") };
}

export function issueText(issue) {
  // Selected names and parser messages are untrusted. Render as text only.
  const message = String(issue.message ?? "").replace(/[\u0000-\u001f\u007f]/g, " ").slice(0, 400);
  const hint = {
    RENDER_REGION_MISSING: " Check the attachment path and atlas region name.",
    RENDER_REGION_AMBIGUOUS: " Check duplicate atlas region names and indices.",
    RENDER_PAGE_MISSING: " Check the atlas page and selected image.",
    RENDER_ATTACHMENT_MISSING: " Check the slot attachment and skin.",
  }[issue.code] ?? "";
  const line = Number.isSafeInteger(issue.line) ? ` · line ${issue.line}` : "";
  return `${issue.code ?? "PREVIEW"}${line} · ${message}${hint}`;
}
