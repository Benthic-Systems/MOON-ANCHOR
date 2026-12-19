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

// The planner output directory is fully generated, so each build replaces it
// wholesale from a staging directory. Nothing from an earlier build (private
// icons, stale data files, old fonts) can survive, and nothing is deleted
// piecemeal based on guesses about what the builder once wrote.
function replaceDirectory(targetDir, stagedDir) {
  const parent = path.dirname(targetDir);
  let backup = null;
  if (fs.existsSync(targetDir)) {
    backup = path.join(parent, `.${path.basename(targetDir)}-old-${process.pid}-${Date.now()}`);
    fs.renameSync(targetDir, backup);
  }
  try {
    fs.renameSync(stagedDir, targetDir);
  } catch (error) {
    if (backup) {
      try {
        fs.renameSync(backup, targetDir);
      } catch {
        // Keep the original error; the backup path is still on disk.
      }
    }
    throw error;
  }
  if (backup) {
    fs.rmSync(backup, { recursive: true, force: true });
  }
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

  const resolvedSource = path.resolve(SOURCE_DIR);
  const relativeToSource = path.relative(resolvedSource, outDir);
  if (relativeToSource === '' || (!relativeToSource.startsWith('..') && !path.isAbsolute(relativeToSource))) {
    fail(`refusing to write inside the planner source directory: ${outDir}`);
  }
  if (path.resolve(outDir) === path.resolve(REPO_ROOT)) {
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
  if (path.resolve(plannerDir) === resolvedSource) {
    fail(`refusing to write planner output into the planner source directory: ${plannerDir}`);
  }
  if (fs.existsSync(plannerDir) && fs.lstatSync(plannerDir).isSymbolicLink()) {
    fail(`refusing to replace a symlinked planner output directory: ${plannerDir}`);
  }
  if (!fs.existsSync(FONTS_SOURCE) || !fs.statSync(FONTS_SOURCE).isDirectory()) {
    fail(`missing fonts directory: ${FONTS_SOURCE}`);
  }

  const landingOut = path.join(outDir, HTML_NAME);
  const stagingDir = fs.mkdtempSync(path.join(outDir, '.ap-planner-staging-'));
  try {
    fs.cpSync(FONTS_SOURCE, path.join(stagingDir, 'fonts'), { recursive: true });
    fs.writeFileSync(path.join(stagingDir, HTML_NAME), finalHtml);
    fs.writeFileSync(path.join(stagingDir, dataName), data);
    if (withIcons) {
      fs.copyFileSync(iconsScript, path.join(stagingDir, 'card-icons.js'));
      fs.cpSync(imagesDir, path.join(stagingDir, 'images'), { recursive: true });
    }

    // Verify the staged output, not just the source.
    const stagedHtml = fs.readFileSync(path.join(stagingDir, HTML_NAME), 'utf8');
    if (!referencesRelativeData(stagedHtml, dataName)) {
      fail(`staged ${HTML_NAME} does not reference ${dataName} relatively`);
    }
    assertFile(path.join(stagingDir, dataName), 'staged data file');

    replaceDirectory(plannerDir, stagingDir);
  } finally {
    fs.rmSync(stagingDir, { recursive: true, force: true });
  }
  fs.writeFileSync(landingOut, LANDING_HTML);

  const htmlOut = path.join(plannerDir, HTML_NAME);
  const dataOut = path.join(plannerDir, dataName);
  const htmlSize = fs.statSync(htmlOut).size;
  const dataSize = fs.statSync(dataOut).size;
  console.log(`build-site: wrote ${landingOut}`);
  console.log(`build-site: wrote ${htmlOut} (${htmlSize} bytes)`);
  console.log(`build-site: wrote ${dataOut} (${dataSize} bytes)`);
  console.log(`build-site: OK (planner under ${PLANNER_DIR}/${withIcons ? ', local card icons' : ''}, no external dependencies)`);
}

if (require.main === module) {
  main();
}

module.exports = { referencesRelativeData, rewriteDataReference, replaceDirectory };
