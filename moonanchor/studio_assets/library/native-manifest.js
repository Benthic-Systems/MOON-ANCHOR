/** Native 3.8.99 Character Studio manifest. No Spine 4.x metadata. */
export const NATIVE_MANIFEST_SCHEMA = "moon-anchor-character-studio/1";

export function isNativeSpineVersion(version) {
  return typeof version === "string" && /^3\.8\./.test(version);
}

const MAX_PREVIEW_PAGE_SIDE = 4096;

/** Enforce the Workbench preview's image and atlas page size contract. */
export function assertStudioAtlas(atlas) {
  if (!atlas || !Array.isArray(atlas.pages) || !Array.isArray(atlas.diagnostics)) {
    throw new TypeError("Studio preview requires a parsed atlas.");
  }
  if (atlas.hasErrors) {
    const errors = atlas.diagnostics.filter((item) => item.severity === "error").length;
    const error = new Error("TWICE rejected the atlas with " + errors + " error(s)");
    error.code = "STUDIO_ATLAS_INVALID";
    throw error;
  }
  if (atlas.pages.some((page) => !Number.isInteger(page.width) || !Number.isInteger(page.height)
      || page.width <= 0 || page.height <= 0
      || page.width > MAX_PREVIEW_PAGE_SIDE || page.height > MAX_PREVIEW_PAGE_SIDE)) {
    const error = new Error("Studio preview atlas page sides must be integers from 1 to 4096.");
    error.code = "STUDIO_ATLAS_PAGE_SIZE_LIMIT";
    throw error;
  }
  return atlas;
}

export function pageNamesFromAtlas(atlasText) {
  const names = [];
  for (const raw of String(atlasText ?? "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.includes(":")) continue;
    if (/\.(png|jpe?g|webp)$/i.test(line)) names.push(line);
  }
  return [...new Set(names)];
}

/**
 * Build a manifest from native data. Throws NATIVE_SPINE_VERSION_UNSUPPORTED
 * for anything that is not Spine 3.8.x.
 */
export function createNativeManifest({
  id, category = "Other", displayName = null,
  skeletonFile, atlasFile, skeletonJson, pageNames = [],
}) {
  if (!id || typeof id !== "string") throw new TypeError("character id is required");
  const spineVersion = skeletonJson?.skeleton?.spine ?? null;
  if (!isNativeSpineVersion(spineVersion)) {
    const error = new Error('character "' + id + '" is not native Spine 3.8.x (got ' + spineVersion + ")");
    error.code = "NATIVE_SPINE_VERSION_UNSUPPORTED";
    error.spineVersion = spineVersion;
    throw error;
  }
  return {
    schema: NATIVE_MANIFEST_SCHEMA,
    id,
    category,
    displayName: displayName ?? id,
    spineVersion,
    skeleton: skeletonFile,
    atlas: atlasFile,
    pages: pageNames.map((name) => ({ name })),
  };
}

export function assertNativeManifest(value) {
  if (!value || value.schema !== NATIVE_MANIFEST_SCHEMA) throw new TypeError("not a native Character Studio manifest");
  if (!isNativeSpineVersion(value.spineVersion)) throw new TypeError("manifest is not Spine 3.8.x");
  if ("spine" in value || "skeletonMeta" in value) throw new TypeError("manifest carries converted Spine metadata");
  if (!value.skeleton || !value.atlas) throw new TypeError("manifest is missing skeleton or atlas");
  return value;
}
