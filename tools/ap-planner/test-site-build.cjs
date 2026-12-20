'use strict';

// Static site checks for the landing page and GitHub Pages output.
const assert = require('node:assert/strict');
const childProcess = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const sourceDir = __dirname;
const buildScript = path.join(sourceDir, 'build-site.cjs');

function buildToTemp() {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'moon-anchor-site-'));
  const result = childProcess.spawnSync(process.execPath, [buildScript, outDir], { encoding: 'utf8' });
  if (result.status !== 0) {
    fs.rmSync(outDir, { recursive: true, force: true });
    assert.fail('build-site.cjs failed: ' + (result.stderr || result.stdout));
  }
  return outDir;
}

function sha256(filePath) {
  return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex');
}

test('landing page is self-contained and declares site metadata', () => {
  const outDir = buildToTemp();
  try {
    const landing = fs.readFileSync(path.join(outDir, 'index.html'), 'utf8');
    assert.equal(landing, fs.readFileSync(path.join(sourceDir, 'landing.html'), 'utf8'), 'landing page is copied verbatim');
    assert.match(landing, /<meta http-equiv="Content-Security-Policy" content="default-src 'none';/);
    assert.match(landing, /<link rel="canonical" href="https:\/\/benthic-systems\.github\.io\/MOON-ANCHOR\/">/);
    assert.match(landing, /<link rel="icon" type="image\/svg\+xml" href="favicon\.svg">/);
    assert.match(landing, /<meta property="og:title" content="MOON ANCHOR/);
    assert.match(landing, /<meta property="og:url" content="https:\/\/benthic-systems\.github\.io\/MOON-ANCHOR\/">/);
    assert.match(landing, /<meta name="twitter:card" content="summary">/);
    assert.match(landing, /<a class="skip-link" href="#main">/);
    assert.match(landing, /<main id="main">/);
    assert.match(landing, /<a class="mark" href="#top">MOON ANCHOR<\/a>/);
    assert.match(landing, /href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/releases"/);
    assert.match(landing, /href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/blob\/main\/docs\/README\.md"/);

    const scripts = [...landing.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)];
    assert.equal(scripts.length, 1, 'landing page should have exactly one inline script');
    assert.doesNotMatch(scripts[0][0], /\bsrc\s*=/, 'landing page must not load external scripts');
    assert.match(scripts[0][1], /location\.hash/, 'landing page forwards the URL fragment to the planner');

    for (const tag of landing.match(/<(?:link|img|script)\b[^>]*>/gi) || []) {
      if (/\brel\s*=\s*["']canonical["']/i.test(tag)) continue;
      assert.doesNotMatch(tag, /\b(?:href|src)\s*=\s*["'](?:https?:)?\/\//i, 'external resource: ' + tag);
    }

    const favicon = path.join(outDir, 'favicon.svg');
    assert.ok(fs.statSync(favicon).isFile(), 'favicon must be copied to the site root');
    assert.match(fs.readFileSync(favicon, 'utf8'), /<svg\b[^>]*xmlns="http:\/\/www\.w3\.org\/2000\/svg"/);
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
  }
});

test('planner output bundles the favicon and keeps its CSP', () => {
  const outDir = buildToTemp();
  try {
    const plannerDir = path.join(outDir, 'AP-PLANNER');
    const html = fs.readFileSync(path.join(plannerDir, 'index.html'), 'utf8');
    assert.match(html, /<link rel="icon" type="image\/svg\+xml" href="favicon\.svg">/);
    assert.match(html, /<meta http-equiv="Content-Security-Policy" content="default-src 'none';/);
    const favicon = path.join(plannerDir, 'favicon.svg');
    assert.ok(fs.statSync(favicon).isFile(), 'favicon must be copied next to the planner page');
    assert.equal(sha256(favicon), sha256(path.join(sourceDir, 'favicon.svg')));
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
  }
});

test('site build output is deterministic across output directories', () => {
  const first = buildToTemp();
  const second = buildToTemp();
  try {
    const firstPlanner = fs.readdirSync(path.join(first, 'AP-PLANNER')).sort();
    const secondPlanner = fs.readdirSync(path.join(second, 'AP-PLANNER')).sort();
    assert.deepEqual(firstPlanner, secondPlanner);
    const dataName = firstPlanner.find((name) => /^card-data\.[0-9a-f]{10}\.js$/.test(name));
    assert.ok(dataName, 'missing hashed card data file');
    for (const relative of [
      'index.html',
      'favicon.svg',
      path.join('AP-PLANNER', 'index.html'),
      path.join('AP-PLANNER', dataName),
      path.join('AP-PLANNER', 'favicon.svg'),
    ]) {
      assert.equal(sha256(path.join(first, relative)), sha256(path.join(second, relative)), 'non-deterministic output: ' + relative);
    }
  } finally {
    fs.rmSync(first, { recursive: true, force: true });
    fs.rmSync(second, { recursive: true, force: true });
  }
});
