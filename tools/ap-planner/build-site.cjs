'use strict';

// Deterministic static site build for the AP planner.
// Usage: node tools/ap-planner/build-site.cjs [outDir]
// Defaults to <repo root>/dist.

const fs = require('node:fs');
const path = require('node:path');

const SOURCE_DIR = __dirname;
const REPO_ROOT = path.resolve(SOURCE_DIR, '..', '..');
const HTML_SOURCE = path.join(SOURCE_DIR, 'card-ledger-v2.html');
const DATA_SOURCE = path.join(SOURCE_DIR, 'card-data.js');
const HTML_NAME = 'index.html';
const DATA_NAME = 'card-data.js';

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

function referencesRelativeData(html) {
  const scriptSrcPattern = /<script\b[^>]*\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)')[^>]*>/gi;
  let found = false;
  let match;
  while ((match = scriptSrcPattern.exec(html)) !== null) {
    const src = match[1] !== undefined ? match[1] : match[2];
    if (src === DATA_NAME || src === `./${DATA_NAME}`) {
      found = true;
    } else if (src.endsWith(DATA_NAME)) {
      fail(`HTML references ${DATA_NAME} non-relatively: ${src}`);
    }
  }
  return found;
}

function main() {
  const arg = process.argv[2];
  if (process.argv.length > 3) {
    fail('usage: node tools/ap-planner/build-site.cjs [outDir]');
  }
  if (arg !== undefined && arg.trim() === '') {
    fail('usage: node tools/ap-planner/build-site.cjs [outDir]');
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
  if (!referencesRelativeData(html)) {
    fail(`HTML source does not reference ${DATA_NAME} relatively: ${HTML_SOURCE}`);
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

  const htmlOut = path.join(outDir, HTML_NAME);
  const dataOut = path.join(outDir, DATA_NAME);

  fs.copyFileSync(HTML_SOURCE, htmlOut);
  fs.copyFileSync(DATA_SOURCE, dataOut);

  // Verify the copied output, not just the source.
  const copiedHtml = fs.readFileSync(htmlOut, 'utf8');
  if (!referencesRelativeData(copiedHtml)) {
    fail(`copied ${HTML_NAME} does not reference ${DATA_NAME} relatively: ${htmlOut}`);
  }
  assertFile(dataOut, 'copied data file');

  const htmlSize = fs.statSync(htmlOut).size;
  const dataSize = fs.statSync(dataOut).size;
  console.log(`build-site: wrote ${htmlOut} (${htmlSize} bytes)`);
  console.log(`build-site: wrote ${dataOut} (${dataSize} bytes)`);
  console.log(`build-site: OK (2 files, no external dependencies)`);
}

main();
