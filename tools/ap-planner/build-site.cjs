'use strict';

// Deterministic static site build for the AP planner.
// Usage: node tools/ap-planner/build-site.cjs [--with-icons] [outDir]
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
const ICON_MANIFEST = '.card-icons-manifest.json';
const GAME_ICON_NAME = /^T_[A-Za-z]{3}_\d{3}_Icon\.png$/;
const FONTS_SOURCE = path.join(SOURCE_DIR, 'fonts');
const LANDING_HTML = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MOON ANCHOR</title>
<style>
:root{color-scheme:dark}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b1022;color:#f0f4ff;font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:34rem;padding:2rem}h1{margin:0 0 .5rem;letter-spacing:-.04em}p{color:#b9c9e4;margin:0 0 1rem}a{color:#78e6ef}a:focus-visible{outline:3px solid #f0f4ff;outline-offset:3px}
</style>
</head>
<body><main>
<h1>MOON ANCHOR</h1>
<p>Content modding tools for Fate/EXTRA Record.</p>
<p><a id="planner-link" href="AP-PLANNER/">AP Planner</a> - plan command card combinations within your AP budget.</p>
</main>
<script>
(() => {
  const link = document.getElementById('planner-link');
  if (link && location.hash) link.setAttribute('href', link.getAttribute('href') + location.hash);
})();
</script>
</body>
</html>
`;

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

function listFiles(dir, prefix = '') {
  const files = [];
  if (!fs.existsSync(dir)) return files;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
    if (entry.isDirectory()) {
      files.push(...listFiles(path.join(dir, entry.name), rel));
    } else {
      files.push(rel);
    }
  }
  return files;
}

function removeEmptyDirs(dir) {
  if (!fs.existsSync(dir) || !fs.statSync(dir).isDirectory()) return;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) removeEmptyDirs(path.join(dir, entry.name));
  }
  if (fs.readdirSync(dir).length === 0) fs.rmdirSync(dir);
}

// The manifest records exactly which files an icon build generated. Older
// builds had no manifest, so fall back to evidence: image references in the
// generated script, files copied from the source images directory, and the
// game's icon filename pattern. Anything else is treated as unrelated and kept.
function generatedIconFiles(plannerDir, sourceImagesDir) {
  const generated = new Set();
  const manifestPath = path.join(plannerDir, ICON_MANIFEST);
  if (fs.existsSync(manifestPath)) {
    try {
      const parsed = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
      if (!Array.isArray(parsed)) throw new Error('not an array');
      for (const rel of parsed) {
        if (typeof rel === 'string') generated.add(rel);
      }
      return generated;
    } catch {
      fail(`private icon manifest is corrupted: ${manifestPath}\nRemove ${path.join(plannerDir, 'images')} and ${path.join(plannerDir, 'card-icons.js')} manually, then rebuild.`);
    }
  }

  const iconsPath = path.join(plannerDir, 'card-icons.js');
  const imagesOut = path.join(plannerDir, 'images');
  let iconsText = '';
  try {
    iconsText = fs.readFileSync(iconsPath, 'utf8');
  } catch {
    iconsText = '';
  }
  if (iconsText.includes('AP_PLANNER_ICONS')) {
    generated.add('card-icons.js');
    for (const match of iconsText.matchAll(/images\/[^"'\s]+\.png/g)) {
      generated.add(match[0]);
    }
  }
  for (const rel of listFiles(imagesOut, 'images')) {
    const relativeToImages = rel.slice('images/'.length);
    if (GAME_ICON_NAME.test(path.basename(rel))) {
      generated.add(rel);
    } else if (sourceImagesDir && fs.existsSync(path.join(sourceImagesDir, relativeToImages))) {
      generated.add(rel);
    }
  }
  return generated;
}

function removeGeneratedIcons(plannerDir, sourceImagesDir) {
  const generated = generatedIconFiles(plannerDir, sourceImagesDir);
  const plannerRoot = path.resolve(plannerDir) + path.sep;
  const removed = [];
  for (const rel of generated) {
    const full = path.resolve(plannerDir, rel);
    if (!full.startsWith(plannerRoot)) continue;
    if (fs.existsSync(full)) {
      fs.rmSync(full, { force: true });
      removed.push(rel);
    }
  }
  fs.rmSync(path.join(plannerDir, ICON_MANIFEST), { force: true });
  removeEmptyDirs(path.join(plannerDir, 'images'));
  return removed;
}

function main() {
  const args = process.argv.slice(2);
  const withIcons = args.includes('--with-icons');
  const positional = args.filter(a => a !== '--with-icons');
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

  const html = fs.readFileSync(HTML_SOURCE, 'utf8');
  if (!referencesRelativeData(html, DATA_BASENAME)) {
    fail(`HTML source does not reference ${DATA_BASENAME} relatively: ${HTML_SOURCE}`);
  }
  const data = fs.readFileSync(DATA_SOURCE);
  const dataName = `${DATA_BASENAME.replace(/\.js$/, '')}.${crypto.createHash('sha256').update(data).digest('hex').slice(0, 10)}.js`;
  const builtHtml = rewriteDataReference(html, dataName);
  if (!referencesRelativeData(builtHtml, dataName)) {
    fail(`built ${HTML_NAME} does not reference ${dataName} relatively`);
  }
  let finalHtml = builtHtml;
  const iconsScript = path.join(SOURCE_DIR, 'card-icons.js');
  const imagesDir = path.join(SOURCE_DIR, 'images');
  if (withIcons) {
    assertFile(iconsScript, 'card icons script');
    if (!fs.existsSync(imagesDir) || !fs.statSync(imagesDir).isDirectory()) {
      fail(`missing images directory: ${imagesDir}`);
    }
    const dataTag = `<script src="${dataName}"></script>`;
    if (!finalHtml.includes(dataTag)) {
      fail(`cannot locate the data script tag to inject card icons`);
    }
    finalHtml = finalHtml.replace(dataTag, dataTag + '\n<script src="card-icons.js"></script>');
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
  fs.mkdirSync(plannerDir, { recursive: true });
  if (!fs.existsSync(FONTS_SOURCE) || !fs.statSync(FONTS_SOURCE).isDirectory()) {
    fail(`missing fonts directory: ${FONTS_SOURCE}`);
  }
  fs.cpSync(FONTS_SOURCE, path.join(plannerDir, 'fonts'), { recursive: true });

  const htmlOut = path.join(plannerDir, HTML_NAME);
  const dataOut = path.join(plannerDir, dataName);
  const landingOut = path.join(outDir, HTML_NAME);
  const previousData = previousDataFiles(plannerDir);

  fs.writeFileSync(htmlOut, finalHtml);
  fs.writeFileSync(dataOut, data);
  fs.writeFileSync(landingOut, LANDING_HTML);
  if (withIcons) {
    removeGeneratedIcons(plannerDir, imagesDir);
    // Record what will be generated before copying, so a failed copy can never
    // leave private files that a later normal build can't attribute.
    const manifestPath = path.join(plannerDir, ICON_MANIFEST);
    const tempManifest = manifestPath + '.tmp';
    const expected = ['card-icons.js', ...listFiles(imagesDir, 'images')];
    fs.writeFileSync(tempManifest, JSON.stringify(expected, null, 2) + '\n');
    fs.renameSync(tempManifest, manifestPath);
    fs.copyFileSync(iconsScript, path.join(plannerDir, 'card-icons.js'));
    fs.cpSync(imagesDir, path.join(plannerDir, 'images'), { recursive: true });
  } else {
    // Never leave private game assets behind from an earlier --with-icons build.
    removeGeneratedIcons(plannerDir, imagesDir);
  }

  // Verify the copied output, not just the source.
  const copiedHtml = fs.readFileSync(htmlOut, 'utf8');
  if (!referencesRelativeData(copiedHtml, dataName)) {
    fail(`copied ${HTML_NAME} does not reference ${dataName} relatively: ${htmlOut}`);
  }
  assertFile(dataOut, 'copied data file');

  const removed = removeStaleDataFiles(plannerDir, dataName, previousData);

  const htmlSize = fs.statSync(htmlOut).size;
  const dataSize = fs.statSync(dataOut).size;
  if (removed.length) {
    console.log(`build-site: removed ${removed.length} stale data file(s)`);
  }
  console.log(`build-site: wrote ${landingOut}`);
  console.log(`build-site: wrote ${htmlOut} (${htmlSize} bytes)`);
  console.log(`build-site: wrote ${dataOut} (${dataSize} bytes)`);
  console.log(`build-site: OK (planner under ${PLANNER_DIR}/${withIcons ? ', local card icons' : ''}, no external dependencies)`);
}

if (require.main === module) {
  main();
}

module.exports = {
  referencesRelativeData,
  rewriteDataReference,
  previousDataFiles,
  removeStaleDataFiles,
  removeGeneratedIcons,
  isSamePath,
  isInside,
};
