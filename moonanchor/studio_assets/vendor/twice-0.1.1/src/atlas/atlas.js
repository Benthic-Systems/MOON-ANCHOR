/**
 * Native Spine 3.8.99 texture atlas parser.
 *
 * Atlas coordinates are Y-down pixels from the page's top-left corner.
 * A region's `size` is its unrotated packed size. When `rotate` is true the
 * region occupies a swapped (height by width) footprint on the page, stored
 * 90 degrees counter clockwise (public Spine atlas format documentation).
 */
const IMAGE_EXTENSION = /\.(png|jpg|jpeg|webp)$/i;
const KNOWN_PAGE_KEYS = new Set(["size", "format", "filter", "repeat", "pma", "scale"]);
const KNOWN_REGION_KEYS = new Set(["xy", "size", "orig", "offset", "rotate", "index", "bounds", "offsets", "split", "pad"]);
const KNOWN_FORMATS = new Set(["Alpha", "Intensity", "LuminanceAlpha", "RGB565", "RGBA4444", "RGB888", "RGBA8888"]);
const SUPPORTED_FORMATS = new Set(["RGBA8888"]);
const SUPPORTED_ROTATIONS = new Set([0, 90, 180, 270]);

function diagnostic(severity, code, message, extra = {}) {
  return { severity, code, message, ...extra };
}

function numbers(value, count, code, context, diagnostics) {
  const parts = String(value).split(",").map((part) => Number(part.trim()));
  if (parts.length !== count || parts.some((part) => !Number.isFinite(part))) {
    diagnostics.push(diagnostic("error", code, `Expected ${count} finite numbers, got "${value}".`, context));
    return null;
  }
  return parts;
}

function parseRaw(text, diagnostics) {
  const pages = [];
  let page = null;
  let region = null;
  let lineNumber = 0;
  for (const rawLine of text.split(/\r?\n/)) {
    lineNumber += 1;
    const line = rawLine.trim();
    if (line === "") {
      region = null;
      continue;
    }
    const colon = line.indexOf(":");
    if (colon >= 0) {
      const key = line.slice(0, colon).trim();
      const value = line.slice(colon + 1).trim();
      if (region) region.properties[key] = value;
      else if (page) page.properties[key] = value;
      else diagnostics.push(diagnostic("error", "ATLAS_PROPERTY_BEFORE_PAGE", `Property "${key}" appears before any page.`, { line: lineNumber }));
      continue;
    }
    if (IMAGE_EXTENSION.test(line)) {
      page = { name: line, properties: {}, regions: [], line: lineNumber };
      pages.push(page);
      region = null;
      continue;
    }
    if (!page) {
      diagnostics.push(diagnostic("error", "ATLAS_REGION_BEFORE_PAGE", `Region "${line}" appears before any page.`, { line: lineNumber }));
      continue;
    }
    region = { name: line, properties: {}, line: lineNumber };
    page.regions.push(region);
  }
  return pages;
}

function normalizePage(raw, index, diagnostics) {
  const context = { page: raw.name, line: raw.line };
  const size = raw.properties.size !== undefined
    ? numbers(raw.properties.size, 2, "ATLAS_PAGE_SIZE_INVALID", context, diagnostics)
    : null;
  const width = size ? size[0] : 0;
  const height = size ? size[1] : 0;
  if (!size || width <= 0 || height <= 0) {
    diagnostics.push(diagnostic("error", "ATLAS_PAGE_SIZE_INVALID", `Page "${raw.name}" has no valid size.`, context));
  }
  const format = raw.properties.format || "RGBA8888";
  if (!KNOWN_FORMATS.has(format)) {
    diagnostics.push(diagnostic("warning", "ATLAS_PAGE_FORMAT_UNKNOWN", `Unknown page format "${format}".`, context));
  } else if (!SUPPORTED_FORMATS.has(format)) {
    diagnostics.push(diagnostic("warning", "ATLAS_PAGE_FORMAT_UNSUPPORTED", `Page format "${format}" is not supported by the MVP; RGBA8888 is required.`, context));
  }
  const filterParts = String(raw.properties.filter || "Linear, Linear").split(",").map((part) => part.trim());
  const filterMin = filterParts[0] || "Linear";
  const filterMag = filterParts[1] || filterMin;
  const repeat = raw.properties.repeat || "none";
  const pma = String(raw.properties.pma || "false").toLowerCase() === "true";
  for (const key of Object.keys(raw.properties)) {
    if (!KNOWN_PAGE_KEYS.has(key)) diagnostics.push(diagnostic("warning", "ATLAS_PAGE_PROPERTY_UNKNOWN", `Unknown page property "${key}".`, context));
  }
  return {
    index,
    name: raw.name,
    width,
    height,
    format,
    filterMin,
    filterMag,
    repeat,
    pma,
    alphaMode: pma ? "premultiplied" : "straight",
    regions: [],
    line: raw.line,
  };
}

function normalizeRegion(raw, page, diagnostics) {
  const context = { page: page.name, region: raw.name, line: raw.line };
  const properties = raw.properties;
  let x;
  let y;
  let width;
  let height;
  let originalWidth;
  let originalHeight;
  let offsetX;
  let offsetY;

  if (properties.bounds !== undefined) {
    const bounds = numbers(properties.bounds, 4, "ATLAS_REGION_BOUNDS_INVALID", context, diagnostics);
    if (!bounds) return null;
    [x, y, width, height] = bounds;
    if (properties.offsets !== undefined) {
      const offsets = numbers(properties.offsets, 4, "ATLAS_REGION_OFFSETS_INVALID", context, diagnostics);
      if (!offsets) return null;
      [offsetX, offsetY, originalWidth, originalHeight] = offsets;
    } else {
      offsetX = 0;
      offsetY = 0;
      originalWidth = width;
      originalHeight = height;
    }
  } else {
    if (properties.xy === undefined || properties.size === undefined) {
      diagnostics.push(diagnostic("error", "ATLAS_REGION_BOUNDS_MISSING", "Region needs xy/size or bounds.", context));
      return null;
    }
    const xy = numbers(properties.xy, 2, "ATLAS_REGION_XY_INVALID", context, diagnostics);
    const size = numbers(properties.size, 2, "ATLAS_REGION_SIZE_INVALID", context, diagnostics);
    if (!xy || !size) return null;
    [x, y] = xy;
    [width, height] = size;
    if (properties.orig !== undefined) {
      const orig = numbers(properties.orig, 2, "ATLAS_REGION_ORIG_INVALID", context, diagnostics);
      if (!orig) return null;
      [originalWidth, originalHeight] = orig;
    } else {
      originalWidth = width;
      originalHeight = height;
    }
    if (properties.offset !== undefined) {
      const offset = numbers(properties.offset, 2, "ATLAS_REGION_OFFSET_INVALID", context, diagnostics);
      if (!offset) return null;
      [offsetX, offsetY] = offset;
    } else {
      offsetX = 0;
      offsetY = 0;
    }
  }

  if (width < 0 || height < 0 || originalWidth < 0 || originalHeight < 0) {
    diagnostics.push(diagnostic("error", "ATLAS_REGION_DIMENSIONS_INVALID", "Region dimensions must be non-negative.", context));
    return null;
  }

  let rotation = 0;
  if (properties.rotate !== undefined) {
    const value = String(properties.rotate).trim().toLowerCase();
    if (value === "true") rotation = 90;
    else if (value === "false") rotation = 0;
    else {
      const numeric = Number(value);
      if (!Number.isFinite(numeric)) {
        diagnostics.push(diagnostic("error", "ATLAS_REGION_ROTATION_INVALID", `Invalid rotation "${properties.rotate}".`, context));
        return null;
      }
      rotation = ((numeric % 360) + 360) % 360;
    }
  }
  if (!SUPPORTED_ROTATIONS.has(rotation)) {
    diagnostics.push(diagnostic("warning", "ATLAS_REGION_ROTATION_UNSUPPORTED", `Rotation ${rotation} is not a multiple of 90; only 0, 90, 180 and 270 are supported.`, context));
  }

  const index = properties.index !== undefined ? Number(properties.index) : -1;
  if (!Number.isInteger(index)) {
    diagnostics.push(diagnostic("error", "ATLAS_REGION_INDEX_INVALID", `Invalid region index "${properties.index}".`, context));
    return null;
  }

  for (const key of Object.keys(properties)) {
    if (!KNOWN_REGION_KEYS.has(key)) diagnostics.push(diagnostic("warning", "ATLAS_REGION_PROPERTY_UNKNOWN", `Unknown region property "${key}".`, context));
  }

  const swapped = rotation === 90 || rotation === 270;
  const packedWidth = swapped ? height : width;
  const packedHeight = swapped ? width : height;
  const outOfBounds = page.width > 0 && page.height > 0
    && (x < 0 || y < 0 || x + packedWidth > page.width || y + packedHeight > page.height);
  if (outOfBounds) {
    diagnostics.push(diagnostic("error", "ATLAS_REGION_OUT_OF_BOUNDS", `Region footprint ${packedWidth}x${packedHeight} at ${x},${y} exceeds page ${page.width}x${page.height}.`, context));
  }

  return {
    name: raw.name,
    page: page.name,
    pageIndex: page.index,
    pageWidth: page.width,
    pageHeight: page.height,
    index,
    x,
    y,
    width,
    height,
    originalWidth,
    originalHeight,
    offsetX,
    offsetY,
    rotation,
    rotated: rotation !== 0,
    packedWidth,
    packedHeight,
    outOfBounds,
    line: raw.line,
  };
}

export function parseAtlas(text) {
  if (typeof text !== "string") throw new TypeError("Atlas text must be a string.");
  const diagnostics = [];
  const rawPages = parseRaw(text, diagnostics);
  const pages = [];
  const regions = [];
  const pageNames = new Set();

  rawPages.forEach((rawPage, pageIndex) => {
    const page = normalizePage(rawPage, pageIndex, diagnostics);
    if (pageNames.has(page.name)) diagnostics.push(diagnostic("warning", "ATLAS_PAGE_DUPLICATE", `Duplicate page name "${page.name}".`, { page: page.name }));
    pageNames.add(page.name);
    rawPage.regions.forEach((rawRegion) => {
      const region = normalizeRegion(rawRegion, page, diagnostics);
      if (!region) return;
      page.regions.push(region);
      regions.push(region);
    });
    pages.push(page);
  });

  const regionsByName = new Map();
  for (const region of regions) {
    const list = regionsByName.get(region.name) || [];
    if (list.some((candidate) => candidate.index === region.index)) {
      diagnostics.push(diagnostic("error", "ATLAS_REGION_DUPLICATE", `Duplicate region "${region.name}" with index ${region.index}.`, { region: region.name, page: region.page }));
    }
    list.push(region);
    regionsByName.set(region.name, list);
  }

  if (pages.length === 0) diagnostics.push(diagnostic("error", "ATLAS_NO_PAGES", "Atlas contains no pages.", {}));

  return {
    pages,
    regions,
    regionsByName,
    diagnostics,
    hasErrors: diagnostics.some((entry) => entry.severity === "error"),
  };
}

export function findRegion(atlas, name, index = null) {
  const candidates = atlas.regionsByName.get(name) || [];
  if (index !== null) return candidates.find((region) => region.index === index) || null;
  if (candidates.length === 1) return candidates[0];
  if (candidates.length === 0) return null;
  throw new Error(`Atlas region "${name}" is ambiguous; specify an index.`);
}