'use strict';

// Deterministic static site build for the AP planner.
// Usage: node tools/ap-planner/build-site.cjs [outDir]
// Defaults to <repo root>/dist.

const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const SOURCE_DIR = __dirname;
const REPO_ROOT = path.resolve(SOURCE_DIR, '..', '..');
const HTML_SOURCE = path.join(SOURCE_DIR, 'card-ledger-v2.html');
const DATA_SOURCE = path.join(SOURCE_DIR, 'card-data.js');
const HTML_NAME = 'index.html';
const DATA_BASENAME = 'card-data.js';
const PLANNER_DIR = 'AP-PLANNER';
const FONTS_SOURCE = path.join(SOURCE_DIR, 'fonts');
const IMAGES_SOURCE = path.join(SOURCE_DIR, 'images');
const ICONS_SCRIPT = path.join(SOURCE_DIR, 'card-icons.js');
const LANDING_SOURCE = path.join(SOURCE_DIR, 'landing.html');
const GUIDES_SOURCE = path.join(SOURCE_DIR, 'guides');
const GUIDES_DIR = 'guides';
const GUIDE_FILES = [
  'guide.css',
  'install-mods.html',
  'make-mods.html',
  'images/main-window.png',
  'images/install-plan.png',
  'images/updates-dialog.png',
];
const LOGO_SOURCE = path.join(SOURCE_DIR, 'logo.svg');
const OG_IMAGE_SOURCE = path.join(SOURCE_DIR, 'og-image.png');

function fail(message) {
  console.error(`build-site: ${message}`);
  process.exit(1);
}

function assertFile(filePath, label) {
  let stat;
  try {
    stat = fs.statSync(filePath);
  } catch {
    fail(`missing ${label}: ${filePath}`);
  }
  if (!stat.isFile()) {
    fail(`${label} is not a file: ${filePath}`);
  }
  if (stat.size === 0) {
    fail(`${label} is empty: ${filePath}`);
  }
}

function assertDir(dirPath, label) {
  if (!fs.existsSync(dirPath) || !fs.statSync(dirPath).isDirectory()) {
    fail(`missing ${label}: ${dirPath}`);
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
    if (src === dataName || src === `./${dataName}`) {
      found = true;
    } else if (src.endsWith(dataName)) {
      fail(`HTML references ${dataName} non-relatively: ${src}`);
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
    fail(`expected exactly one relative ${DATA_BASENAME} script reference in HTML, found ${replacements}`);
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

function main() {
  const args = process.argv.slice(2);
  // --with-icons is retained for backward compatibility and ignored: card icons
  // are always bundled now.
  const positional = args.filter((a) => a !== '--with-icons');
  if (positional.length > 1) {
    fail('usage: node tools/ap-planner/build-site.cjs [--with-icons] [outDir]');
  }
  const arg = positional[0];
  if (arg !== undefined && arg.trim() === '') {
    fail('usage: node tools/ap-planner/build-site.cjs [--with-icons] [outDir]');
  }

  const outDir = arg !== undefined
    ? path.resolve(process.cwd(), arg)
    : path.join(REPO_ROOT, 'dist');

  if (isSamePath(outDir, SOURCE_DIR) || isInside(outDir, SOURCE_DIR)) {
    fail(`refusing to write inside the planner source directory: ${outDir}`);
  }
  if (isSamePath(outDir, REPO_ROOT)) {
    fail(`refusing to write into the repository root: ${outDir}`);
  }

  assertFile(HTML_SOURCE, 'HTML source');
  assertFile(DATA_SOURCE, 'data source');
  assertFile(LANDING_SOURCE, 'landing HTML source');

  const html = fs.readFileSync(HTML_SOURCE, 'utf8');
  const landingHtml = fs.readFileSync(LANDING_SOURCE, 'utf8');
  if (!referencesRelativeData(html, DATA_BASENAME)) {
    fail(`HTML source does not reference ${DATA_BASENAME} relatively: ${HTML_SOURCE}`);
  }
  const data = fs.readFileSync(DATA_SOURCE);
  const dataName = `${DATA_BASENAME.replace(/\.js$/, '')}.${crypto.createHash('sha256').update(data).digest('hex').slice(0, 10)}.js`;
  const builtHtml = rewriteDataReference(html, dataName);
  if (!referencesRelativeData(builtHtml, dataName)) {
    fail(`built ${HTML_NAME} does not reference ${dataName} relatively`);
  }

  try {
    fs.mkdirSync(outDir, { recursive: true });
    if (!fs.statSync(outDir).isDirectory()) {
      fail(`output path is not a directory: ${outDir}`);
    }
  } catch (error) {
    if (error && error.code) {
      fail(`cannot create output directory ${outDir}: ${error.message}`);
    }
    throw error;
  }

  const plannerDir = path.join(outDir, PLANNER_DIR);
  if (isSamePath(plannerDir, SOURCE_DIR) || isInside(plannerDir, SOURCE_DIR) || isInside(SOURCE_DIR, plannerDir)) {
    fail(`refusing to write planner output into the planner source directory: ${plannerDir}`);
  }
  if (fs.existsSync(plannerDir) && fs.lstatSync(plannerDir).isSymbolicLink()) {
    fail(`refusing to write into a symlinked planner output directory: ${plannerDir}`);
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

  // Verify the copied output, not just the source.
  const copiedHtml = fs.readFileSync(htmlOut, 'utf8');
  if (!referencesRelativeData(copiedHtml, dataName)) {
    fail(`copied ${HTML_NAME} does not reference ${dataName} relatively: ${htmlOut}`);
  }
  assertFile(dataOut, 'copied data file');
  assertFile(path.join(plannerDir, 'card-icons.js'), 'copied card icons script');
  for (const name of ['logo.svg', 'favicon.svg']) {
    assertFile(path.join(outDir, name), 'copied ' + name);
    assertFile(path.join(plannerDir, name), 'copied planner ' + name);
  }
  assertFile(path.join(outDir, 'og-image.png'), 'copied social card');

  const removed = removeStaleDataFiles(plannerDir, dataName, previousData);

  const htmlSize = fs.statSync(htmlOut).size;
  const dataSize = fs.statSync(dataOut).size;
  if (removed.length) {
    console.log(`build-site: removed ${removed.length} stale data file(s)`);
  }
  console.log(`build-site: wrote ${landingOut}`);
  console.log(`build-site: wrote ${htmlOut} (${htmlSize} bytes)`);
  console.log(`build-site: wrote ${dataOut} (${dataSize} bytes)`);
  console.log(`build-site: OK (planner under ${PLANNER_DIR}/ with bundled card icons, no external dependencies)`);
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
};
