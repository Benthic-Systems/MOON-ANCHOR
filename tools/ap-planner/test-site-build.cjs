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
const logoSvg = path.join(sourceDir, 'logo.svg');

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

test('brand logo uses the warm inverse-Moon-Cell palette', () => {
  const svg = fs.readFileSync(logoSvg, 'utf8');
  assert.match(svg, /<svg\b[^>]*xmlns="http:\/\/www\.w3\.org\/2000\/svg"/);
  for (const color of ['#07070a', '#efeae0', '#ff4d5e', '#e8c27a']) {
    assert.ok(svg.includes(color), 'logo should use brand color ' + color);
  }
});

test('landing page is self-contained and declares site metadata', () => {
  const outDir = buildToTemp();
  try {
    const landing = fs.readFileSync(path.join(outDir, 'index.html'), 'utf8');
    assert.equal(landing, fs.readFileSync(path.join(sourceDir, 'landing.html'), 'utf8'), 'landing page is copied verbatim');
    assert.ok(landing.includes(
      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; font-src \'self\'; img-src \'self\'; base-uri \'none\'; form-action \'none\'">'
    ), 'landing CSP should block external resources while allowing inline style/script');
    assert.doesNotMatch(landing, /<(?:iframe|object|embed)\b/i);
    assert.doesNotMatch(landing, /<meta\b[^>]*\bhttp-equiv\s*=\s*["']refresh["']/i);
    assert.doesNotMatch(landing, /@import\b/i);
    assert.doesNotMatch(landing, /\burl\(\s*["']?(?:https?:)?\/\//i);
    assert.match(landing, /<link rel="canonical" href="https:\/\/benthic-systems\.github\.io\/MOON-ANCHOR\/">/);
    assert.match(landing, /<link rel="icon" type="image\/svg\+xml" href="favicon\.svg">/);
    assert.match(landing, /<meta property="og:title" content="MOON ANCHOR/);
    assert.match(landing, /<meta property="og:url" content="https:\/\/benthic-systems\.github\.io\/MOON-ANCHOR\/">/);
    assert.match(landing, /<meta property="og:image" content="https:\/\/benthic-systems\.github\.io\/MOON-ANCHOR\/og-image\.png">/);
    assert.match(landing, /<meta property="og:image:width" content="1200">/);
    assert.match(landing, /<meta property="og:image:height" content="630">/);
    assert.match(landing, /<meta name="twitter:card" content="summary_large_image">/);
    assert.match(landing, /href="#download">Download<\/a>/);
    assert.match(landing, /class="button button-primary" href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/releases\/latest\/download\/moonanchor-win64\.zip">Download for Windows/);
    assert.match(landing, /class="button" href="AP-PLANNER\/">Open AP Planner<\/a>/);
    assert.match(landing, /id="download"/);
    assert.equal((landing.match(/class="step-card"/g) || []).length, 3, 'expected three get-started steps');
    assert.match(landing, /<span class="small-label">Step 01<\/span>[\s\S]*?<h3>Download<\/h3>/);
    assert.match(landing, /<span class="small-label">Step 02<\/span>[\s\S]*?<h3>Verify &amp; unzip<\/h3>/);
    assert.match(landing, /<span class="small-label">Step 03<\/span>[\s\S]*?<h3>Run &amp; restore<\/h3>/);
    assert.match(landing, /SHA256SUMS-windows-exe/);
    assert.match(landing, /repak\.exe/);
    assert.match(landing, /href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/blob\/main\/docs\/releasing\.md">Checksum steps/);
    assert.match(landing, /href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/blob\/main\/README\.md#windows-players-no-python-required">Windows quick start/);
    assert.equal((landing.match(/https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/releases\/latest\/download\/moonanchor-win64\.zip/g) || []).length, 2, 'expected hero and step download links');
    const steps = landing.slice(landing.indexOf('id="download"'), landing.indexOf('id="about"'));
    assert.ok(steps.indexOf('Step 01') >= 0 && steps.indexOf('Step 01') < steps.indexOf('Step 02') && steps.indexOf('Step 02') < steps.indexOf('Step 03'), 'get-started steps must be ordered 01, 02, 03');
    assert.match(steps, /Get <code>moonanchor-win64\.zip<\/code>/);
    assert.match(steps, /Compare the SHA-256 with <code>SHA256SUMS-windows-exe<\/code>/);
    assert.match(steps, /Double-click <code>moonanchor\.exe<\/code> to open the desktop mod manager/);
    assert.match(landing, /<meta name="twitter:image" content="https:\/\/benthic-systems\.github\.io\/MOON-ANCHOR\/og-image\.png">/);
    assert.match(landing, /<a class="skip-link" href="#main">/);
    assert.match(landing, /<main id="main">/);
    assert.match(landing, /<a class="mark" href="#top"><img class="mark-icon" src="logo\.svg" alt="" width="28" height="28"><span>MOON ANCHOR<\/span><\/a>/);
    assert.match(landing, /<img class="hero-mark" src="logo\.svg" alt="" width="156" height="156">/);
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

    for (const name of ['logo.svg', 'favicon.svg']) {
      const copied = path.join(outDir, name);
      assert.ok(fs.statSync(copied).isFile(), 'expected ' + name + ' in site output');
      assert.equal(sha256(copied), sha256(logoSvg), name + ' should match the brand logo source');
    }
    const socialCard = path.join(outDir, 'og-image.png');
    assert.ok(fs.statSync(socialCard).isFile(), 'expected og-image.png in site output');
    assert.equal(sha256(socialCard), sha256(path.join(sourceDir, 'og-image.png')));
    const png = fs.readFileSync(socialCard);
    assert.deepEqual([...png.subarray(0, 8)], [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], 'social card must be a PNG');
    assert.equal(png.readUInt32BE(16), 1200, 'social card width');
    assert.equal(png.readUInt32BE(20), 630, 'social card height');
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
  }
});

test('planner output bundles the brand mark and keeps its CSP', () => {
  const outDir = buildToTemp();
  try {
    const plannerDir = path.join(outDir, 'AP-PLANNER');
    const html = fs.readFileSync(path.join(plannerDir, 'index.html'), 'utf8');
    assert.match(html, /<link rel="icon" type="image\/svg\+xml" href="favicon\.svg">/);
    assert.match(html, /<img class="hero-mark" src="logo\.svg" alt="" width="72" height="72">/);
    assert.match(html, /<meta http-equiv="Content-Security-Policy" content="default-src 'none';/);
    for (const name of ['logo.svg', 'favicon.svg']) {
      const copied = path.join(plannerDir, name);
      assert.ok(fs.statSync(copied).isFile(), 'expected ' + name + ' next to the planner page');
      assert.equal(sha256(copied), sha256(logoSvg));
    }
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
  }
});

test('beginner guides are copied with local resources and linked from the landing page', () => {
  const outDir = buildToTemp();
  try {
    const landing = fs.readFileSync(path.join(outDir, 'index.html'), 'utf8');
    assert.match(landing, /href="guides\/install-mods\.html">Install guide<\/a>/);
    assert.match(landing, /href="guides\/make-mods\.html">Make mods<\/a>/);
    assert.match(landing, /href="guides\/install-mods\.html">Beginner install guide<\/a>/);
    assert.match(landing, /href="guides\/make-mods\.html">Make your first mod<\/a>/);
    const expectedCsp = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'self\'; font-src \'self\'; img-src \'self\'; base-uri \'none\'; form-action \'none\'">';
    for (const file of ['guide.css', 'install-mods.html', 'make-mods.html', 'images/main-window.png', 'images/install-plan.png', 'images/updates-dialog.png']) {
      const copied = path.join(outDir, 'guides', ...file.split('/'));
      assert.ok(fs.statSync(copied).isFile(), 'expected copied guide file ' + file);
      assert.equal(sha256(copied), sha256(path.join(sourceDir, 'guides', ...file.split('/'))), 'guide file differs from source: ' + file);
    }
    const install = fs.readFileSync(path.join(outDir, 'guides', 'install-mods.html'), 'utf8');
    assert.ok(install.includes(expectedCsp), 'install guide must keep its CSP meta');
    for (const image of ['images/main-window.png', 'images/install-plan.png', 'images/updates-dialog.png']) {
      assert.ok(install.includes('src="' + image + '"'), 'install guide missing ' + image);
    }
    assert.match(install, /Close Fate\/EXTRA Record first/);
    assert.match(install, /Update selected/);
    assert.match(install, /Remove selected/);
    const make = fs.readFileSync(path.join(outDir, 'guides', 'make-mods.html'), 'utf8');
    assert.ok(make.includes(expectedCsp), 'make guide must keep its CSP meta');
    assert.match(make, /href="install-mods\.html"/);
    assert.match(make, /locres\.replace_string/);
    assert.match(make, /datatable\.set_cell/);
    assert.match(make, /raw\.replace_asset/);
    assert.match(make, /moonanchor preflight/);
    assert.match(make, /moonanchor bundle/);
    for (const html of [install, make]) {
      assert.doesNotMatch(html, /<script\b/i, 'guides must not need scripts');
      for (const tag of html.match(/<(?:link|img)\b[^>]*>/gi) || []) {
        if (/\brel\s*=\s*["']canonical["']/i.test(tag)) continue;
        assert.doesNotMatch(tag, /\b(?:href|src)\s*=\s*["'](?:https?:)?\/\//i, 'guide resource must be local: ' + tag);
        const target = (tag.match(/\b(?:href|src)\s*=\s*["']([^"']+)["']/i) || [])[1];
        assert.ok(target && !target.startsWith('/'), 'guide resource must be relative: ' + tag);
        const resolved = path.resolve(path.dirname(path.join(outDir, 'guides', 'index.html')), target);
        assert.ok(fs.existsSync(resolved), 'missing guide resource ' + target);
      }
    }
    const css = fs.readFileSync(path.join(outDir, 'guides', 'guide.css'), 'utf8');
    assert.doesNotMatch(css, /https?:\/\//i);
    assert.match(css, /url\('\.\.\/AP-PLANNER\/fonts\//);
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
      'logo.svg',
      'favicon.svg',
      'og-image.png',
      path.join('AP-PLANNER', 'index.html'),
      path.join('AP-PLANNER', dataName),
      path.join('AP-PLANNER', 'logo.svg'),
      path.join('AP-PLANNER', 'favicon.svg'),
      path.join('guides', 'install-mods.html'),
      path.join('guides', 'make-mods.html'),
      path.join('guides', 'guide.css'),
      path.join('guides', 'images', 'main-window.png'),
    ]) {
      assert.equal(sha256(path.join(first, relative)), sha256(path.join(second, relative)), 'non-deterministic output: ' + relative);
    }
  } finally {
    fs.rmSync(first, { recursive: true, force: true });
    fs.rmSync(second, { recursive: true, force: true });
  }
});
