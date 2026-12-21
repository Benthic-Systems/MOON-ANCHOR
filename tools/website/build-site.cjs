'use strict';

// Deterministic static site build for the project site and AP planner.
// Usage: node tools/website/build-site.cjs [--with-icons] [--catalog catalog.json] [outDir]
// Defaults to <repo root>/dist. A default tools/website/catalog.json is used
// when present; otherwise the Mod Browser renders its empty state.

const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const WEBSITE_DIR = __dirname;
// The AP Planner keeps its own source, tests, roadmap, card data, and the
// shared font/brand assets it references relative to itself.
const PLANNER_SOURCE_DIR = path.resolve(WEBSITE_DIR, '..', 'ap-planner');
const REPO_ROOT = path.resolve(WEBSITE_DIR, '..', '..');
const HTML_SOURCE = path.join(PLANNER_SOURCE_DIR, 'card-ledger-v2.html');
const DATA_SOURCE = path.join(PLANNER_SOURCE_DIR, 'card-data.js');
const HTML_NAME = 'index.html';
const DATA_BASENAME = 'card-data.js';
const PLANNER_DIR = 'AP-PLANNER';
const FONTS_SOURCE = path.join(PLANNER_SOURCE_DIR, 'fonts');
const IMAGES_SOURCE = path.join(PLANNER_SOURCE_DIR, 'images');
const ICONS_SCRIPT = path.join(PLANNER_SOURCE_DIR, 'card-icons.js');
const LANDING_SOURCE = path.join(WEBSITE_DIR, 'landing.html');
const MOD_BROWSER_SOURCE = path.join(WEBSITE_DIR, 'mod-browser.html');
const MOD_BROWSER_CSS_SOURCE = path.join(WEBSITE_DIR, 'mod-browser.css');
const MODS_DIR = 'mods';
const GUIDES_SOURCE = path.join(WEBSITE_DIR, 'guides');
const GUIDES_DIR = 'guides';
const GUIDE_FILES = [
  'guide.css',
  'install-mods.html',
  'make-mods.html',
  'images/main-window.png',
  'images/install-plan.png',
  'images/updates-dialog.png',
];
const LOGO_SOURCE = path.join(PLANNER_SOURCE_DIR, 'logo.svg');
const OG_IMAGE_SOURCE = path.join(WEBSITE_DIR, 'og-image.png');
const DEFAULT_CATALOG_SOURCE = path.join(WEBSITE_DIR, 'catalog.json');

const USAGE =
  'usage: node tools/website/build-site.cjs [--with-icons] [--catalog catalog.json] [outDir]';

function fail(message) {
  console.error('build-site: ' + message);
  process.exit(1);
}

function assertFile(filePath, label) {
  let stat;
  try {
    stat = fs.statSync(filePath);
  } catch {
    fail('missing ' + label + ': ' + filePath);
  }
  if (!stat.isFile()) {
    fail(label + ' is not a file: ' + filePath);
  }
  if (stat.size === 0) {
    fail(label + ' is empty: ' + filePath);
  }
}

function assertDir(dirPath, label) {
  if (!fs.existsSync(dirPath) || !fs.statSync(dirPath).isDirectory()) {
    fail('missing ' + label + ': ' + dirPath);
  }
}

// Windows paths are case-insensitive, so compare canonicalized paths instead
// of raw strings. realpath resolves symlinks, junctions and the on-disk casing
// of the nearest existing ancestor; any missing segments are appended back.
function comparablePath(target) {
  let resolved = path.resolve(target);
  const missing = [];
  for (;;) {
    try {
      const real = fs.realpathSync.native(resolved);
      resolved = missing.length ? path.join(real, ...missing.reverse()) : real;
      break;
    } catch {
      const parent = path.dirname(resolved);
      if (parent === resolved) break;
      missing.push(path.basename(resolved));
      resolved = parent;
    }
  }
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

function isSamePath(a, b) {
  return comparablePath(a) === comparablePath(b);
}

function isInside(child, parent) {
  const childPath = comparablePath(child);
  const parentPath = comparablePath(parent);
  if (childPath === parentPath) return false;
  const prefix = parentPath.endsWith(path.sep) ? parentPath : parentPath + path.sep;
  return childPath.startsWith(prefix);
}

function referencesRelativeData(html, dataName) {
  const scriptSrcPattern = /<script\b[^>]*\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)')[^>]*>/gi;
  let found = false;
  let match;
  while ((match = scriptSrcPattern.exec(html)) !== null) {
    const src = match[1] !== undefined ? match[1] : match[2];
    if (src === dataName || src === './' + dataName) {
      found = true;
    } else if (src.endsWith(dataName)) {
      fail('HTML references ' + dataName + ' non-relatively: ' + src);
    }
  }
  return found;
}

function rewriteDataReference(html, dataName) {
  const pattern = /(<script\b[^>]*\bsrc\s*=\s*)(["'])(\.\/)?card-data\.js\2/gi;
  let replacements = 0;
  const out = html.replace(pattern, (match, prefix, quote, relative) => {
    replacements++;
    return prefix + quote + (relative || '') + dataName + quote;
  });
  if (replacements !== 1) {
    fail('expected exactly one relative ' + DATA_BASENAME + ' script reference in HTML, found ' + replacements);
  }
  return out;
}

function previousDataFiles(outDir) {
  const htmlPath = path.join(outDir, HTML_NAME);
  let html;
  try {
    html = fs.readFileSync(htmlPath, 'utf8');
  } catch {
    return [];
  }
  const scriptSrcPattern = /<script\b[^>]*\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)')[^>]*>/gi;
  const names = [];
  let match;
  while ((match = scriptSrcPattern.exec(html)) !== null) {
    const src = match[1] !== undefined ? match[1] : match[2];
    const name = src.replace(/^\.\//, '');
    if (/^card-data\.[0-9a-f]{10}\.js$/.test(name)) {
      names.push(name);
    }
  }
  return names;
}

function removeStaleDataFiles(outDir, dataName, previousNames) {
  const stale = [...new Set(previousNames)].filter((name) =>
    name !== dataName && fs.existsSync(path.join(outDir, name))
  );
  for (const name of stale) {
    fs.rmSync(path.join(outDir, name));
  }
  return stale;
}

// ---------------------------------------------------------------------------
// Static mod catalog
//
// The Python catalog loader is authoritative. This build repeats its strict
// schema essentials so the Mod Browser never publishes a malformed catalog:
// exact fields, bounded sizes, lowercase SHA-256, safe bundle paths, unique
// sorted mod ids, and validated display metadata. It does not verify bundles
// (they are not part of the site) and cannot detect duplicate JSON keys.
// ---------------------------------------------------------------------------

const BUNDLE_PROFILE = 'record.pc';
const BUNDLE_FORMAT_VERSION = 1;
const SUPPORTED_MANIFEST_FORMATS = new Set(['1.0.0', '1.1.0', '1.2.0']);
const CATALOG_MAX_BYTES = 4 * 1024 * 1024;
const CATALOG_MAX_ENTRIES = 1000;
const CATALOG_MAX_BUNDLE_BYTES = 256 * 1024 * 1024;
const CATALOG_MAX_URL_LENGTH = 2048;
const SHA256_RE = /^[0-9a-f]{64}$/;
const MOD_ID_RE = /^[a-z][a-z0-9-]{0,63}$/;
const RELATIVE_SEGMENT_RE = /^[A-Za-z0-9._-]+$/;
const RESERVED_NAME_RE = /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$/i;
// Match the Python loader: reject Cc, Cf, Cs, Zl, and Zp code points.
const UNSAFE_TEXT_RE = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;
const DISPLAY_FIELDS = new Set(['name', 'description', 'author', 'version', 'homepage', 'tags']);
const MAX_DISPLAY_NAME = 120;
const MAX_DISPLAY_DESCRIPTION = 500;
const MAX_DISPLAY_AUTHOR = 100;
const MAX_DISPLAY_VERSION = 32;
const MAX_DISPLAY_TAGS = 10;
const MAX_DISPLAY_TAG = 32;

class CatalogError extends Error {}

function catalogFail(message) {
  throw new CatalogError(message);
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function isInt(value) {
  return typeof value === 'number' && Number.isSafeInteger(value);
}

function codePointLength(value) {
  let count = 0;
  for (const char of value) count += 1;
  return count;
}

// Approximate Python's str.casefold. Upper-then-lower captures the common
// multi-character folds (for example ß -> SS -> ss and ﬁ -> FI -> fi); the
// final replacement covers the capital sharp s, which lowercases to ß.
function caseFold(value) {
  let folded = '';
  for (const char of value) {
    // Python casefold leaves dotless i unchanged; whole-string casing would
    // turn it into "i" and falsely collide with "I".
    if (char === '\u0131') {
      folded += char;
      continue;
    }
    folded += char.toUpperCase().toLowerCase().replace(/\u00df/g, 'ss');
  }
  return folded;
}

function displayText(value, label, maxLength) {
  if (
    typeof value !== 'string' ||
    !value ||
    value !== value.trim() ||
    codePointLength(value) > maxLength ||
    UNSAFE_TEXT_RE.test(value)
  ) {
    catalogFail(label + ' is invalid');
  }
  return value;
}

function exactKeys(value, expected, label) {
  if (!isObject(value)) catalogFail(label + ' must be an object');
  const keys = Object.keys(value);
  const missing = [...expected].filter((key) => !(key in value));
  const unknown = keys.filter((key) => !expected.has(key));
  if (missing.length || unknown.length) {
    const details = [];
    if (missing.length) details.push('missing ' + missing.sort().join(', '));
    if (unknown.length) details.push('unknown ' + unknown.sort().join(', '));
    catalogFail(label + ' has ' + details.join('; '));
  }
  return value;
}

function validateModId(value, label) {
  if (typeof value !== 'string' || !MOD_ID_RE.test(value)) {
    catalogFail(label + ' is not a valid mod id');
  }
  if (RESERVED_NAME_RE.test(value)) {
    catalogFail(label + ' uses a reserved Windows name');
  }
  return value;
}

function parseHttpsUrl(value, label, suffix) {
  if (
    typeof value !== 'string' ||
    !value ||
    codePointLength(value) > CATALOG_MAX_URL_LENGTH ||
    value !== value.trim() ||
    value.includes('\\') ||
    /[\u0000-\u0020\u007f"<>^\x60{|}]/.test(value)
  ) {
    catalogFail(label + ' must be a plain https URL');
  }
  let parsed;
  try {
    parsed = new URL(value);
  } catch {
    catalogFail(label + ' is not a valid https URL');
  }
  if (
    parsed.protocol !== 'https:' ||
    !parsed.hostname ||
    parsed.username ||
    parsed.password ||
    parsed.hash
  ) {
    catalogFail(label + ' must be a plain https URL without credentials or a fragment');
  }
  if (suffix !== undefined && !parsed.pathname.toLowerCase().endsWith(suffix)) {
    catalogFail(label + ' must end with ' + suffix);
  }
  return value;
}

function validateBundleUrl(value, label) {
  if (typeof value !== 'string' || codePointLength(value) > CATALOG_MAX_URL_LENGTH) {
    catalogFail(label + ' must be at most ' + CATALOG_MAX_URL_LENGTH + ' characters');
  }
  if (!value || value !== value.trim() || value.includes('\u0000') || value.includes('\\')) {
    catalogFail(label + ' contains unsafe characters');
  }
  if (value.startsWith('https://')) {
    return parseHttpsUrl(value, label, '.moonmod');
  }
  if (value.includes('://') || value.startsWith('/') || value.split('/', 1)[0].includes(':')) {
    catalogFail(label + ' must be relative or https');
  }
  const parts = value.split('/');
  if (!parts.length || parts.some((part) => part === '' || part === '.' || part === '..')) {
    catalogFail(label + ' must not escape or use empty segments');
  }
  for (const part of parts) {
    if (!RELATIVE_SEGMENT_RE.test(part) || RESERVED_NAME_RE.test(part.split('.', 1)[0])) {
      catalogFail(label + ' contains an unsafe segment');
    }
  }
  if (!value.toLowerCase().endsWith('.moonmod')) {
    catalogFail(label + ' must end with .moonmod');
  }
  return value;
}

function validateSha256(value, label) {
  if (typeof value !== 'string' || !SHA256_RE.test(value)) {
    catalogFail(label + ' must be a lowercase SHA-256 hex digest');
  }
  return value;
}

function validateSize(value, label, positive) {
  if (!isInt(value) || value < 0 || (positive && value === 0)) {
    catalogFail(label + ' must be a non-negative integer');
  }
  return value;
}

function parseDisplay(value, label) {
  if (!isObject(value)) catalogFail(label + ' must be an object');
  for (const key of Object.keys(value)) {
    if (!DISPLAY_FIELDS.has(key)) catalogFail(label + ' has unknown field(s): ' + key);
  }
  if (!('name' in value)) catalogFail(label + ' is missing name');
  for (const field of ['description', 'author', 'version', 'homepage']) {
    if (field in value && value[field] === null) catalogFail(label + ' ' + field + ' must be a string');
  }
  const display = {
    name: displayText(value.name, label + ' name', MAX_DISPLAY_NAME),
    description: 'description' in value
      ? displayText(value.description, label + ' description', MAX_DISPLAY_DESCRIPTION)
      : null,
    author: 'author' in value
      ? displayText(value.author, label + ' author', MAX_DISPLAY_AUTHOR)
      : null,
    version: 'version' in value
      ? displayText(value.version, label + ' version', MAX_DISPLAY_VERSION)
      : null,
    homepage: 'homepage' in value
      ? parseHttpsUrl(value.homepage, label + ' homepage')
      : null,
    tags: [],
  };
  if ('tags' in value) {
    if (!Array.isArray(value.tags) || value.tags.length < 1 || value.tags.length > MAX_DISPLAY_TAGS) {
      catalogFail(label + ' tags must contain 1 to ' + MAX_DISPLAY_TAGS + ' items');
    }
    const seen = new Set();
    for (const [index, rawTag] of value.tags.entries()) {
      const tag = displayText(rawTag, label + ' tag ' + (index + 1), MAX_DISPLAY_TAG);
      const folded = caseFold(tag);
      if (seen.has(folded)) catalogFail(label + ' has a duplicate tag: ' + tag);
      seen.add(folded);
      display.tags.push(tag);
    }
  }
  return display;
}

function parseCatalogEntry(value, index, allowDisplay) {
  const label = 'entry ' + index;
  const required = [
    'mod_id',
    'profile',
    'bundle_format_version',
    'manifest_format_version',
    'bundle',
    'pak',
    'source',
  ];
  if (!isObject(value)) catalogFail(label + ' must be an object');
  const allowed = new Set(required);
  if (allowDisplay) allowed.add('display');
  for (const key of required) {
    if (!(key in value)) catalogFail(label + ' is missing ' + key);
  }
  for (const key of Object.keys(value)) {
    if (!allowed.has(key)) catalogFail(label + ' has unknown field ' + key);
  }
  const display = 'display' in value ? parseDisplay(value.display, label + ' display') : null;
  const modId = validateModId(value.mod_id, label + ' mod_id');
  if (value.profile !== BUNDLE_PROFILE) catalogFail(label + ' profile must be ' + BUNDLE_PROFILE);
  if (value.bundle_format_version !== BUNDLE_FORMAT_VERSION) {
    catalogFail(label + ' bundle_format_version must be ' + BUNDLE_FORMAT_VERSION);
  }
  if (!SUPPORTED_MANIFEST_FORMATS.has(value.manifest_format_version)) {
    catalogFail(label + ' manifest_format_version is unsupported');
  }
  const bundle = exactKeys(value.bundle, new Set(['path', 'sha256', 'size']), label + ' bundle');
  const bundleUrl = validateBundleUrl(bundle.path, label + ' bundle path');
  const bundleSha256 = validateSha256(bundle.sha256, label + ' bundle sha256');
  const bundleSize = validateSize(bundle.size, label + ' bundle size', true);
  if (bundleSize > CATALOG_MAX_BUNDLE_BYTES) {
    catalogFail(label + ' bundle size exceeds ' + CATALOG_MAX_BUNDLE_BYTES + ' bytes');
  }
  const pak = exactKeys(value.pak, new Set(['sha256', 'size', 'version', 'mount_point']), label + ' pak');
  const pakSha256 = validateSha256(pak.sha256, label + ' pak sha256');
  validateSize(pak.size, label + ' pak size', true);
  if (typeof pak.version !== 'string' || !pak.version.trim()) {
    catalogFail(label + ' pak version must be a string');
  }
  if (typeof pak.mount_point !== 'string' || !pak.mount_point || pak.mount_point.includes('\u0000')) {
    catalogFail(label + ' pak mount_point must be a string');
  }
  const source = exactKeys(value.source, new Set(['manifest_sha256', 'manifest_size', 'file_count']), label + ' source');
  validateSha256(source.manifest_sha256, label + ' source manifest sha256');
  validateSize(source.manifest_size, label + ' source manifest size', true);
  validateSize(source.file_count, label + ' source file count');
  if (source.file_count < 1 || source.file_count > 100) {
    catalogFail(label + ' source file_count must be between 1 and 100');
  }
  return {
    modId,
    profile: value.profile,
    manifestFormatVersion: value.manifest_format_version,
    bundleUrl,
    bundleSha256,
    bundleSize,
    pakSha256,
    display,
  };
}

function parseModCatalog(value) {
  exactKeys(value, new Set(['catalog_format_version', 'profile', 'entries']), 'mod catalog');
  const version = value.catalog_format_version;
  if (!isInt(version) || (version !== 1 && version !== 2)) {
    catalogFail('unsupported catalog_format_version: ' + JSON.stringify(version));
  }
  if (value.profile !== BUNDLE_PROFILE) {
    catalogFail("mod catalog profile must be 'record.pc'");
  }
  const rawEntries = value.entries;
  if (!Array.isArray(rawEntries) || rawEntries.length < 1 || rawEntries.length > CATALOG_MAX_ENTRIES) {
    catalogFail('entries must contain 1 to ' + CATALOG_MAX_ENTRIES + ' entries');
  }
  const entries = rawEntries.map((entry, index) => parseCatalogEntry(entry, index + 1, version >= 2));
  const seenIds = new Set();
  const seenUrls = new Set();
  for (const entry of entries) {
    if (seenIds.has(entry.modId)) catalogFail('duplicate mod_id in catalog: ' + entry.modId);
    if (seenUrls.has(entry.bundleUrl)) catalogFail('duplicate bundle path in catalog: ' + entry.bundleUrl);
    seenIds.add(entry.modId);
    seenUrls.add(entry.bundleUrl);
  }
  const sorted = [...entries].sort((a, b) => (a.modId < b.modId ? -1 : a.modId > b.modId ? 1 : 0));
  if (entries.some((entry, index) => entry.modId !== sorted[index].modId)) {
    catalogFail('catalog entries must be sorted by mod_id');
  }
  return { formatVersion: version, profile: value.profile, entries };
}

function loadCatalog(catalogPath) {
  let raw;
  try {
    const stat = fs.statSync(catalogPath);
    if (!stat.isFile()) fail('catalog source is not a file: ' + catalogPath);
    if (stat.size > CATALOG_MAX_BYTES) fail('catalog JSON exceeds 4 MiB: ' + catalogPath);
    raw = fs.readFileSync(catalogPath);
  } catch (error) {
    if (error instanceof CatalogError) throw error;
    fail('cannot read catalog ' + catalogPath + ': ' + error.message);
  }
  let value;
  try {
    value = JSON.parse(raw.toString('utf8'));
  } catch (error) {
    fail('catalog JSON is malformed: ' + error.message);
  }
  try {
    return parseModCatalog(value);
  } catch (error) {
    if (error instanceof CatalogError) fail('invalid catalog ' + catalogPath + ': ' + error.message);
    throw error;
  }
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  })[char]);
}

function formatBytes(bytes) {
  if (bytes < 1024) return bytes + ' B';
  let value = bytes;
  let unit = 'B';
  for (const next of ['KiB', 'MiB', 'GiB']) {
    if (value < 1024) break;
    value /= 1024;
    unit = next;
  }
  const digits = value >= 100 ? 0 : value >= 10 ? 1 : 2;
  return value.toFixed(digits) + ' ' + unit;
}

function shortHash(hash) {
  return hash.slice(0, 16) + '…';
}

function renderCatalogEntries(catalog) {
  const cards = catalog.entries.map((entry) => {
    const display = entry.display;
    const name = display ? display.name : entry.modId;
    const version = display && display.version
      ? '<span class="mod-version">' + escapeHtml(display.version) + '</span>'
      : '';
    const description = display && display.description
      ? '<p class="mod-desc">' + escapeHtml(display.description) + '</p>'
      : '';
    const meta = [];
    if (display && display.author) {
      meta.push('<span>by ' + escapeHtml(display.author) + '</span>');
    }
    if (display) {
      for (const tag of display.tags) {
        meta.push('<span class="tag">' + escapeHtml(tag) + '</span>');
      }
    }
    const metaBlock = meta.length
      ? '<div class="mod-meta">' + meta.join('') + '</div>'
      : '';
    const homepage = display && display.homepage
      ? '<a class="mod-link" href="' + escapeHtml(display.homepage) + '" rel="noopener noreferrer">Mod homepage <span aria-hidden="true">↗</span></a>'
      : '';
    return '<li class="mod-card">\n' +
      '<div class="mod-head"><h3>' + escapeHtml(name) + '</h3>' + version + '</div>\n' +
      description + '\n' +
      metaBlock +
      '<dl class="integrity">' +
      '<div><dt>Mod ID</dt><dd><code>' + escapeHtml(entry.modId) + '</code></dd></div>' +
      '<div><dt>Bundle path</dt><dd><code>' + escapeHtml(entry.bundleUrl) + '</code></dd></div>' +
      '<div><dt>Bundle size</dt><dd>' + escapeHtml(formatBytes(entry.bundleSize)) + '</dd></div>' +
      '<div><dt>Manifest format</dt><dd>' + escapeHtml(entry.manifestFormatVersion) + '</dd></div>' +
      '<div><dt>Bundle SHA-256</dt><dd><code title="' + escapeHtml(entry.bundleSha256) + '">' + escapeHtml(shortHash(entry.bundleSha256)) + '</code></dd></div>' +
      '<div><dt>Pak SHA-256</dt><dd><code title="' + escapeHtml(entry.pakSha256) + '">' + escapeHtml(shortHash(entry.pakSha256)) + '</code></dd></div>' +
      '</dl>\n' +
      homepage +
      '</li>';
  }).join('\n');
  return '<div class="catalog-summary">\n' +
    '<dl><div><dt>Format</dt><dd>v' + catalog.formatVersion + '</dd></div>' +
    '<div><dt>Profile</dt><dd>' + escapeHtml(catalog.profile) + '</dd></div>' +
    '<div><dt>Entries</dt><dd>' + catalog.entries.length + '</dd></div></dl>\n' +
    '<p class="summary-note">Validated catalog metadata only. The desktop manager re-verifies every bundle and patch pak before installation, and this page never downloads or installs anything.</p>\n' +
    '</div>\n' +
    '<ul class="mod-list">\n' + cards + '\n</ul>';
}

function regionPattern(name) {
  return new RegExp('<!-- ' + name + '_START -->([\\s\\S]*?)<!-- ' + name + '_END -->');
}

function replaceRegion(html, name, replacement) {
  const pattern = regionPattern(name);
  if (!pattern.test(html)) {
    fail('mod browser template is missing the ' + name + ' region');
  }
  return html.replace(pattern, () => replacement);
}

function renderModBrowser(html, catalog) {
  if (!catalog) {
    // Keep the checked-in empty state but drop the marker comments.
    const status = html.match(regionPattern('CATALOG_STATUS'));
    const content = html.match(regionPattern('CATALOG_CONTENT'));
    if (!status || !content) fail('mod browser template is missing catalog regions');
    return replaceRegion(
      replaceRegion(html, 'CATALOG_STATUS', status[1].trim()),
      'CATALOG_CONTENT',
      content[1].trim()
    );
  }
  const count = catalog.entries.length;
  const status = '<span class="status-badge has-catalog">' + count + (count === 1 ? ' entry' : ' entries') + '</span>';
  return replaceRegion(
    replaceRegion(html, 'CATALOG_STATUS', status),
    'CATALOG_CONTENT',
    renderCatalogEntries(catalog)
  );
}

function parseArguments(argv) {
  let catalogPath = null;
  const positional = [];
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    // --with-icons is retained for backward compatibility and ignored: card
    // icons are always bundled now.
    if (arg === '--with-icons') continue;
    if (arg === '--catalog') {
      const value = argv[index + 1];
      if (value === undefined || value === '' || value.startsWith('--')) {
        throw new Error(USAGE);
      }
      catalogPath = value;
      index += 1;
      continue;
    }
    if (arg.startsWith('--catalog=')) {
      const value = arg.slice('--catalog='.length);
      if (!value) throw new Error(USAGE);
      catalogPath = value;
      continue;
    }
    if (arg.startsWith('-')) throw new Error('unknown option: ' + arg);
    positional.push(arg);
  }
  if (positional.length > 1) throw new Error(USAGE);
  if (positional[0] !== undefined && positional[0].trim() === '') throw new Error(USAGE);
  return { catalogPath, outArg: positional[0] };
}

function main() {
  let parsed;
  try {
    parsed = parseArguments(process.argv.slice(2));
  } catch (error) {
    fail(error.message);
  }
  const { catalogPath, outArg } = parsed;
  const outDir = outArg !== undefined
    ? path.resolve(process.cwd(), outArg)
    : path.join(REPO_ROOT, 'dist');

  if (isSamePath(outDir, WEBSITE_DIR) || isInside(outDir, WEBSITE_DIR)) {
    fail('refusing to write inside the website source directory: ' + outDir);
  }
  if (isSamePath(outDir, PLANNER_SOURCE_DIR) || isInside(outDir, PLANNER_SOURCE_DIR)) {
    fail('refusing to write inside the planner source directory: ' + outDir);
  }
  if (isSamePath(outDir, REPO_ROOT)) {
    fail('refusing to write into the repository root: ' + outDir);
  }

  assertFile(HTML_SOURCE, 'HTML source');
  assertFile(DATA_SOURCE, 'data source');
  assertFile(LANDING_SOURCE, 'landing HTML source');
  assertFile(MOD_BROWSER_SOURCE, 'mod browser HTML source');
  assertFile(MOD_BROWSER_CSS_SOURCE, 'mod browser stylesheet');

  let catalog = null;
  if (catalogPath !== null) {
    const resolved = path.resolve(process.cwd(), catalogPath);
    assertFile(resolved, 'catalog source');
    catalog = loadCatalog(resolved);
  } else if (fs.existsSync(DEFAULT_CATALOG_SOURCE)) {
    assertFile(DEFAULT_CATALOG_SOURCE, 'default catalog source');
    catalog = loadCatalog(DEFAULT_CATALOG_SOURCE);
  }

  const html = fs.readFileSync(HTML_SOURCE, 'utf8');
  const landingHtml = fs.readFileSync(LANDING_SOURCE, 'utf8');
  if (!referencesRelativeData(html, DATA_BASENAME)) {
    fail('HTML source does not reference ' + DATA_BASENAME + ' relatively: ' + HTML_SOURCE);
  }
  const data = fs.readFileSync(DATA_SOURCE);
  const dataName = DATA_BASENAME.replace(/\.js$/, '') + '.' + crypto.createHash('sha256').update(data).digest('hex').slice(0, 10) + '.js';
  const builtHtml = rewriteDataReference(html, dataName);
  if (!referencesRelativeData(builtHtml, dataName)) {
    fail('built ' + HTML_NAME + ' does not reference ' + dataName + ' relatively');
  }

  try {
    fs.mkdirSync(outDir, { recursive: true });
    if (!fs.statSync(outDir).isDirectory()) {
      fail('output path is not a directory: ' + outDir);
    }
  } catch (error) {
    if (error && error.code) {
      fail('cannot create output directory ' + outDir + ': ' + error.message);
    }
    throw error;
  }

  const plannerDir = path.join(outDir, PLANNER_DIR);
  if (
    isSamePath(plannerDir, PLANNER_SOURCE_DIR) ||
    isInside(plannerDir, PLANNER_SOURCE_DIR) ||
    isInside(PLANNER_SOURCE_DIR, plannerDir)
  ) {
    fail('refusing to write planner output into the planner source directory: ' + plannerDir);
  }
  if (fs.existsSync(plannerDir) && fs.lstatSync(plannerDir).isSymbolicLink()) {
    fail('refusing to write into a symlinked planner output directory: ' + plannerDir);
  }
  assertDir(FONTS_SOURCE, 'fonts directory');
  assertDir(IMAGES_SOURCE, 'images directory');
  assertFile(ICONS_SCRIPT, 'card icons script');
  assertFile(LOGO_SOURCE, 'logo source');
  assertFile(OG_IMAGE_SOURCE, 'social card source');
  assertDir(GUIDES_SOURCE, 'guides directory');
  for (const relative of GUIDE_FILES) {
    assertFile(path.join(GUIDES_SOURCE, relative), 'guide source ' + relative);
  }
  fs.mkdirSync(plannerDir, { recursive: true });

  const htmlOut = path.join(plannerDir, HTML_NAME);
  const dataOut = path.join(plannerDir, dataName);
  const landingOut = path.join(outDir, HTML_NAME);
  const previousData = previousDataFiles(plannerDir);

  fs.cpSync(FONTS_SOURCE, path.join(plannerDir, 'fonts'), { recursive: true });
  fs.cpSync(IMAGES_SOURCE, path.join(plannerDir, 'images'), { recursive: true });
  fs.copyFileSync(ICONS_SCRIPT, path.join(plannerDir, 'card-icons.js'));
  for (const name of ['logo.svg', 'favicon.svg']) {
    fs.copyFileSync(LOGO_SOURCE, path.join(outDir, name));
    fs.copyFileSync(LOGO_SOURCE, path.join(plannerDir, name));
  }
  fs.copyFileSync(OG_IMAGE_SOURCE, path.join(outDir, 'og-image.png'));
  fs.writeFileSync(htmlOut, builtHtml);
  fs.writeFileSync(dataOut, data);
  fs.writeFileSync(landingOut, landingHtml);

  const guidesOut = path.join(outDir, GUIDES_DIR);
  if (isSamePath(guidesOut, GUIDES_SOURCE) || isInside(GUIDES_SOURCE, guidesOut)) {
    fail('refusing to overwrite guide source directory: ' + guidesOut);
  }
  if (fs.existsSync(guidesOut) && fs.lstatSync(guidesOut).isSymbolicLink()) {
    fail('refusing to write into a symlinked guides output directory: ' + guidesOut);
  }
  fs.cpSync(GUIDES_SOURCE, guidesOut, { recursive: true });
  for (const relative of GUIDE_FILES) {
    assertFile(path.join(guidesOut, relative), 'copied guide file ' + relative);
  }

  const modsOut = path.join(outDir, MODS_DIR);
  if (isSamePath(modsOut, WEBSITE_DIR) || isInside(modsOut, WEBSITE_DIR)) {
    fail('refusing to overwrite mod browser source directory: ' + modsOut);
  }
  if (fs.existsSync(modsOut) && fs.lstatSync(modsOut).isSymbolicLink()) {
    fail('refusing to write into a symlinked mod browser output directory: ' + modsOut);
  }
  fs.mkdirSync(modsOut, { recursive: true });
  const modBrowserOut = path.join(modsOut, HTML_NAME);
  fs.writeFileSync(
    modBrowserOut,
    renderModBrowser(fs.readFileSync(MOD_BROWSER_SOURCE, 'utf8'), catalog)
  );
  fs.copyFileSync(MOD_BROWSER_CSS_SOURCE, path.join(modsOut, 'mod-browser.css'));

  // Verify the copied output, not just the source.
  const copiedHtml = fs.readFileSync(htmlOut, 'utf8');
  if (!referencesRelativeData(copiedHtml, dataName)) {
    fail('copied ' + HTML_NAME + ' does not reference ' + dataName + ' relatively: ' + htmlOut);
  }
  assertFile(dataOut, 'copied data file');
  assertFile(path.join(plannerDir, 'card-icons.js'), 'copied card icons script');
  for (const name of ['logo.svg', 'favicon.svg']) {
    assertFile(path.join(outDir, name), 'copied ' + name);
    assertFile(path.join(plannerDir, name), 'copied planner ' + name);
  }
  assertFile(path.join(outDir, 'og-image.png'), 'copied social card');
  assertFile(modBrowserOut, 'rendered mod browser page');
  assertFile(path.join(modsOut, 'mod-browser.css'), 'copied mod browser stylesheet');

  const removed = removeStaleDataFiles(plannerDir, dataName, previousData);

  const htmlSize = fs.statSync(htmlOut).size;
  const dataSize = fs.statSync(dataOut).size;
  if (removed.length) {
    console.log('build-site: removed ' + removed.length + ' stale data file(s)');
  }
  console.log('build-site: wrote ' + landingOut);
  console.log('build-site: wrote ' + htmlOut + ' (' + htmlSize + ' bytes)');
  console.log('build-site: wrote ' + dataOut + ' (' + dataSize + ' bytes)');
  console.log('build-site: wrote ' + modBrowserOut + ' (' + (catalog ? catalog.entries.length + ' catalog entries' : 'empty catalog state') + ')');
  console.log('build-site: OK (planner under ' + PLANNER_DIR + '/ with bundled card icons, no external dependencies)');
}

if (require.main === module) {
  main();
}

module.exports = {
  referencesRelativeData,
  rewriteDataReference,
  previousDataFiles,
  removeStaleDataFiles,
  isSamePath,
  isInside,
  parseArguments,
  parseModCatalog,
  renderModBrowser,
  renderCatalogEntries,
  formatBytes,
  escapeHtml,
  loadCatalog,
};
