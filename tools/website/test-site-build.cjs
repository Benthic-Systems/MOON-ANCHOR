'use strict';

// Static site checks for the landing page, guides, Mod Browser, and Pages output.
const assert = require('node:assert/strict');
const childProcess = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const sourceDir = __dirname;
const buildScript = path.join(sourceDir, 'build-site.cjs');
// Shared brand/font assets stay beside the AP Planner sources.
const logoSvg = path.join(sourceDir, '..', 'ap-planner', 'logo.svg');
const site = require(buildScript);

function runBuild(extraArgs = []) {
  const outDir = fs.mkdtempSync(path.join(os.tmpdir(), 'moon-anchor-site-'));
  const result = childProcess.spawnSync(
    process.execPath,
    [buildScript, ...extraArgs, outDir],
    { encoding: 'utf8' }
  );
  return { outDir, result };
}

function buildToTemp(extraArgs = []) {
  const { outDir, result } = runBuild(extraArgs);
  if (result.status !== 0) {
    fs.rmSync(outDir, { recursive: true, force: true });
    assert.fail('build-site.cjs failed: ' + (result.stderr || result.stdout));
  }
  return outDir;
}

function buildExpectFailure(extraArgs = []) {
  const { outDir, result } = runBuild(extraArgs);
  try {
    assert.notEqual(result.status, 0, 'expected build-site.cjs to fail');
    return (result.stderr || '') + (result.stdout || '');
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
  }
}

function sha256(filePath) {
  return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex');
}

function writeTempCatalog(value, raw) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'moon-anchor-catalog-'));
  const file = path.join(dir, 'catalog.json');
  fs.writeFileSync(file, raw !== undefined ? raw : JSON.stringify(value, null, 2) + '\n');
  return { dir, file };
}

function catalogEntry(overrides = {}) {
  return {
    mod_id: 'example-mod',
    profile: 'record.pc',
    bundle_format_version: 1,
    manifest_format_version: '1.2.0',
    bundle: {
      path: 'bundles/example-mod.moonmod',
      sha256: 'a'.repeat(64),
      size: 2048,
    },
    pak: {
      sha256: 'b'.repeat(64),
      size: 1024,
      version: '4.27',
      mount_point: '../../../Record/Content/',
    },
    source: {
      manifest_sha256: 'c'.repeat(64),
      manifest_size: 512,
      file_count: 2,
    },
    ...overrides,
  };
}

function catalog(entries) {
  return { catalog_format_version: 2, profile: 'record.pc', entries };
}

test('brand logo uses the warm inverse-Moon-Cell palette', () => {
  const svg = fs.readFileSync(logoSvg, 'utf8');
  assert.match(svg, /<svg\b[^>]*xmlns="http:\/\/www\.w3\.org\/2000\/svg"/);
  for (const color of ['#07070a', '#efeae0', '#ff4d5e', '#e8c27a']) {
    assert.ok(svg.includes(color), 'logo should use brand color ' + color);
  }
});

test('landing page presents the platform and stays self-contained', () => {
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
    assert.match(landing, /<meta name="twitter:image" content="https:\/\/benthic-systems\.github\.io\/MOON-ANCHOR\/og-image\.png">/);

    // Navigation reaches the downloads, documentation, guides, and browser tools.
    assert.match(landing, /class="nav-links"[\s\S]*?href="#tools">Platform<\/a>/);
    assert.match(landing, /class="nav-links"[\s\S]*?href="#guides">Guides<\/a>/);
    assert.match(landing, /class="nav-links"[\s\S]*?href="mods\/">Mod Browser<\/a>/);
    assert.match(landing, /href="#download">Download<\/a>/);
    assert.match(landing, /id="download"/);
    assert.match(landing, /id="guides"/);
    assert.match(landing, /id="about"/);
    assert.match(landing, /href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR">GitHub ↗<\/a>/);

    // Hero actions and platform cards.
    assert.match(landing, /class="button button-primary" href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/releases\/latest\/download\/moonanchor-win64\.zip">Download for Windows/);
    assert.match(landing, /class="button" href="AP-PLANNER\/">Open AP Planner<\/a>/);
    assert.match(landing, /class="button" href="mods\/">Browse mods<\/a>/);
    assert.match(landing, /<h3>AP Planner<\/h3>/);
    assert.match(landing, /<h3>MOON ANCHOR Framework<\/h3>/);
    assert.match(landing, /<h3>Mod Browser<\/h3>/);
    assert.match(landing, /<h3>Guides &amp; reference<\/h3>/);
    assert.match(landing, /v1\.12\.1 stable/);
    assert.match(landing, /href="mods\/">Open Mod Browser/);

    // Get started steps.
    assert.equal((landing.match(/class="step-card"/g) || []).length, 3, 'expected three get-started steps');
    assert.match(landing, /<span class="small-label">Step 01<\/span>[\s\S]*?<h3>Download<\/h3>/);
    assert.match(landing, /<span class="small-label">Step 02<\/span>[\s\S]*?<h3>Verify &amp; unzip<\/h3>/);
    assert.match(landing, /<span class="small-label">Step 03<\/span>[\s\S]*?<h3>Run &amp; explore<\/h3>/);
    assert.match(landing, /SHA256SUMS-windows-exe/);
    assert.match(landing, /repak\.exe/);
    assert.match(landing, /href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/blob\/main\/docs\/releasing\.md">Checksum steps/);
    assert.equal((landing.match(/https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/releases\/latest\/download\/moonanchor-win64\.zip/g) || []).length, 2, 'expected hero and step download links');
    const steps = landing.slice(landing.indexOf('id="download"'), landing.indexOf('id="guides"'));
    assert.ok(steps.indexOf('Step 01') >= 0 && steps.indexOf('Step 01') < steps.indexOf('Step 02') && steps.indexOf('Step 02') < steps.indexOf('Step 03'), 'get-started steps must be ordered 01, 02, 03');
    assert.match(steps, /Get <code>moonanchor-win64\.zip<\/code>/);
    assert.match(steps, /Compare the SHA-256 with <code>SHA256SUMS-windows-exe<\/code>/);
    assert.match(steps, /Double-click <code>moonanchor\.exe<\/code> to open the desktop mod manager/);
    assert.match(steps, /href="guides\/install-mods\.html">Beginner install guide<\/a>/);
    assert.match(steps, /href="guides\/make-mods\.html">Make your first mod<\/a>/);

    // Guides and status stay accurate.
    assert.match(landing, /href="guides\/install-mods\.html"/);
    assert.match(landing, /href="guides\/make-mods\.html"/);
    assert.match(landing, /href="mods\/"/);
    assert.match(landing, /href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/blob\/main\/docs\/README\.md"/);
    assert.match(landing, /Demo layout/);
    assert.match(landing, /2027-01-28/);
    assert.doesNotMatch(landing, /raw\.asset_pack/, 'unimplemented operations must not be advertised');
    assert.match(landing, /Browser tools/);
    assert.match(landing, /Not yet validated/);
    assert.match(landing, /v1\.12\.1/);

    assert.match(landing, /<a class="skip-link" href="#main">/);
    assert.match(landing, /<main id="main">/);
    assert.match(landing, /<a class="mark" href="#top"><img class="mark-icon" src="logo\.svg" alt="" width="28" height="28"><span>MOON ANCHOR<\/span><\/a>/);
    assert.match(landing, /<img class="hero-mark" src="logo\.svg" alt="" width="156" height="156">/);
    assert.match(landing, /href="https:\/\/github\.com\/Benthic-Systems\/MOON-ANCHOR\/releases"/);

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
    assert.match(landing, /href="guides\/install-mods\.html"/);
    assert.match(landing, /href="guides\/make-mods\.html"/);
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
    assert.match(install, /href="\.\.\/mods\/"/);
    assert.match(install, /Mod Browser/);
    const make = fs.readFileSync(path.join(outDir, 'guides', 'make-mods.html'), 'utf8');
    assert.ok(make.includes(expectedCsp), 'make guide must keep its CSP meta');
    assert.match(make, /href="install-mods\.html"/);
    assert.match(make, /href="\.\.\/mods\/"/);
    assert.doesNotMatch(make, /raw\.asset_pack/, 'unimplemented operations must not be documented');
    assert.doesNotMatch(make, /asset-packs/);
    assert.match(make, /locres\.replace_string/);
    assert.match(make, /datatable\.set_cell/);
    assert.match(make, /raw\.replace_asset/);
    assert.match(make, /Get-FileHash/);
    assert.match(make, /SHA-256/);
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

test('mod browser renders an empty state without a bundled catalog', () => {
  const outDir = buildToTemp();
  try {
    const pagePath = path.join(outDir, 'mods', 'index.html');
    const page = fs.readFileSync(pagePath, 'utf8');
    const expectedCsp = '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'self\'; font-src \'self\'; img-src \'self\'; base-uri \'none\'; form-action \'none\'">';
    assert.ok(page.includes(expectedCsp), 'mod browser must keep a strict CSP');
    assert.doesNotMatch(page, /<script\b/i, 'mod browser must stay script-free');
    assert.match(page, /No verified catalog is bundled with this build\./);
    assert.match(page, /No catalog bundled/);
    assert.match(page, /<link rel="canonical" href="https:\/\/benthic-systems\.github\.io\/MOON-ANCHOR\/mods\/">/);
    assert.match(page, /<link rel="icon" type="image\/svg\+xml" href="\.\.\/favicon\.svg">/);
    assert.match(page, /href="\.\.\/">Home<\/a>/);
    assert.match(page, /href="\.\.\/AP-PLANNER\/">AP Planner<\/a>/);
    assert.match(page, /href="\.\.\/guides\/install-mods\.html">Install mods<\/a>/);
    assert.match(page, /href="\.\.\/guides\/make-mods\.html">Make mods<\/a>/);
    assert.match(page, /aria-current="page">Mod Browser<\/a>/);
    assert.match(page, /<a class="skip-link" href="#main">/);
    assert.match(page, /<main id="main">/);
    assert.doesNotMatch(page, /CATALOG_(?:STATUS|CONTENT)_(?:START|END)/, 'build must strip template markers');
    assert.match(page, /Discovery metadata only/);
    for (const tag of page.match(/<(?:link|img)\b[^>]*>/gi) || []) {
      if (/\brel\s*=\s*["']canonical["']/i.test(tag)) continue;
      assert.doesNotMatch(tag, /\b(?:href|src)\s*=\s*["'](?:https?:)?\/\//i, 'external resource: ' + tag);
    }
    const css = path.join(outDir, 'mods', 'mod-browser.css');
    assert.ok(fs.statSync(css).isFile(), 'expected mod browser stylesheet');
    assert.equal(sha256(css), sha256(path.join(sourceDir, 'mod-browser.css')));
    assert.doesNotMatch(fs.readFileSync(css, 'utf8'), /https?:\/\//i);
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
  }
});

test('mod browser renders validated catalog entries and escapes display text', () => {
  const { dir, file } = writeTempCatalog(catalog([
    catalogEntry({
      mod_id: 'alpha-mod',
      bundle: { path: 'bundles/alpha-mod.moonmod', sha256: 'a'.repeat(64), size: 2048 },
      display: {
        name: 'Alpha <Mod> & "Co"',
        description: 'Replaces a demo asset. <script>alert(1)</script>',
        author: 'Example Author',
        version: '1.0.0',
        homepage: 'https://example.test/alpha',
        tags: ['Story', 'QoL'],
      },
    }),
    catalogEntry({
      mod_id: 'beta-mod',
      bundle: { path: 'https://example.test/mods/beta-mod.moonmod', sha256: 'd'.repeat(64), size: 1048576 },
    }),
  ]));
  const outDir = buildToTemp(['--catalog', file]);
  try {
    const page = fs.readFileSync(path.join(outDir, 'mods', 'index.html'), 'utf8');
    assert.match(page, /class="status-badge has-catalog">2 entries<\/span>/);
    assert.match(page, /<h3>Alpha &lt;Mod&gt; &amp; &quot;Co&quot;<\/h3>/);
    assert.doesNotMatch(page, /<h3>Alpha <Mod>/, 'display name must be escaped');
    assert.match(page, /Replaces a demo asset\. &lt;script&gt;alert\(1\)&lt;\/script&gt;/);
    assert.doesNotMatch(page, /<script>alert\(1\)<\/script>/, 'description must not inject markup');
    assert.match(page, /by Example Author/);
    assert.match(page, /class="tag">Story<\/span>/);
    assert.match(page, /class="tag">QoL<\/span>/);
    assert.match(page, /href="https:\/\/example\.test\/alpha" rel="noopener noreferrer"/);
    assert.match(page, /<h3>beta-mod<\/h3>/, 'entries without display metadata fall back to the mod id');
    assert.match(page, /https:\/\/example\.test\/mods\/beta-mod\.moonmod/);
    assert.match(page, /2\.00 KiB/);
    assert.match(page, /1\.00 MiB/);
    assert.match(page, /title="a{64}">a{16}…<\/code>/);
    assert.match(page, /title="d{64}">d{16}…<\/code>/);
    assert.match(page, /<dt>Format<\/dt><dd>v2<\/dd>/);
    assert.match(page, /<dt>Profile<\/dt><dd>record\.pc<\/dd>/);
    assert.match(page, /<dt>Entries<\/dt><dd>2<\/dd>/);
    assert.doesNotMatch(page, /CATALOG_(?:STATUS|CONTENT)_(?:START|END)/);
    assert.doesNotMatch(page, /<script\b/i);
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('mod browser renders a version 1 catalog without display metadata', () => {
  const v1 = catalog([catalogEntry({ display: undefined })]);
  v1.catalog_format_version = 1;
  const { dir, file } = writeTempCatalog(v1);
  const outDir = buildToTemp(['--catalog', file]);
  try {
    const page = fs.readFileSync(path.join(outDir, 'mods', 'index.html'), 'utf8');
    assert.match(page, /<h3>example-mod<\/h3>/);
    assert.match(page, /class="status-badge has-catalog">1 entry<\/span>/);
    assert.doesNotMatch(page, /class="mod-desc"/);
  } finally {
    fs.rmSync(outDir, { recursive: true, force: true });
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('build rejects malformed catalogs instead of publishing them', () => {
  const cases = [
    {
      name: 'uppercase sha256',
      value: catalog([catalogEntry({ bundle: { path: 'bundles/example-mod.moonmod', sha256: 'A'.repeat(64), size: 2048 } })]),
    },
    {
      name: 'path traversal',
      value: catalog([catalogEntry({ bundle: { path: '../example-mod.moonmod', sha256: 'a'.repeat(64), size: 2048 } })]),
    },
    {
      name: 'relative bundle path over 2048 characters',
      value: catalog([catalogEntry({ bundle: { path: 'a'.repeat(2050) + '.moonmod', sha256: 'a'.repeat(64), size: 2048 } })]),
    },
    {
      name: 'unsorted entries',
      value: catalog([catalogEntry({ mod_id: 'zeta-mod' }), catalogEntry({ mod_id: 'alpha-mod', bundle: { path: 'bundles/alpha-mod.moonmod', sha256: 'a'.repeat(64), size: 2048 } })]),
    },
    {
      name: 'duplicate mod id',
      value: catalog([catalogEntry({ mod_id: 'same-mod' }), catalogEntry({ mod_id: 'same-mod', bundle: { path: 'bundles/same-mod-2.moonmod', sha256: 'a'.repeat(64), size: 2048 } })]),
    },
    {
      name: 'display in a version 1 catalog',
      value: { ...catalog([catalogEntry({ display: { name: 'Example' } })]), catalog_format_version: 1 },
    },
    {
      name: 'http homepage',
      value: catalog([catalogEntry({ display: { name: 'Example', homepage: 'http://example.test/' } })]),
    },
    {
      name: 'control character in a display name',
      value: catalog([catalogEntry({ display: { name: 'Bad\u0007Name' } })]),
    },
    {
      name: 'duplicate tags',
      value: catalog([catalogEntry({ display: { name: 'Example', tags: ['Story', 'story'] } })]),
    },
    {
      name: 'oversized bundle',
      value: catalog([catalogEntry({ bundle: { path: 'bundles/example-mod.moonmod', sha256: 'a'.repeat(64), size: 256 * 1024 * 1024 + 1 } })]),
    },
  ];
  for (const entry of cases) {
    const { dir, file } = writeTempCatalog(entry.value);
    try {
      const output = buildExpectFailure(['--catalog', file]);
      assert.match(output, /invalid catalog/i, entry.name + ' should be rejected: ' + output);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }
  const missing = buildExpectFailure(['--catalog', path.join(os.tmpdir(), 'moon-anchor-missing-catalog.json')]);
  assert.match(missing, /missing catalog source/i);
});

test('catalog display names match the shared Python/JS Unicode fixture', () => {
  const fixture = JSON.parse(
    fs.readFileSync(path.join(sourceDir, 'test-fixtures', 'catalog-display-names.json'), 'utf8')
  );
  for (const name of fixture.valid) {
    const parsed = site.parseModCatalog(catalog([catalogEntry({ display: { name } })]));
    assert.equal(parsed.entries[0].display.name, name);
  }
  for (const name of fixture.invalid) {
    assert.throws(
      () => site.parseModCatalog(catalog([catalogEntry({ display: { name } })])),
      'should reject display name ' + JSON.stringify(name)
    );
  }
  for (const tags of fixture.duplicate_tags) {
    assert.throws(
      () => site.parseModCatalog(catalog([catalogEntry({ display: { name: 'Example', tags } })])),
      'should reject case-folded duplicate tags ' + JSON.stringify(tags)
    );
  }
  for (const tags of fixture.distinct_tags) {
    assert.doesNotThrow(
      () => site.parseModCatalog(catalog([catalogEntry({ display: { name: 'Example', tags } })])),
      'should accept distinct tags ' + JSON.stringify(tags)
    );
  }
});

test('catalog parser unit checks', () => {
  const parsed = site.parseModCatalog(catalog([catalogEntry({ display: { name: 'Example', tags: ['Story'] } })]));
  assert.equal(parsed.formatVersion, 2);
  assert.equal(parsed.profile, 'record.pc');
  assert.equal(parsed.entries.length, 1);
  assert.equal(parsed.entries[0].display.name, 'Example');
  assert.deepEqual(parsed.entries[0].display.tags, ['Story']);
  assert.equal(site.formatBytes(0), '0 B');
  assert.equal(site.formatBytes(2048), '2.00 KiB');
  assert.equal(site.formatBytes(1048576), '1.00 MiB');
  assert.equal(site.escapeHtml('<a href="x">&'), '&lt;a href=&quot;x&quot;&gt;&amp;');
  assert.throws(() => site.parseModCatalog({ catalog_format_version: 2, profile: 'record.pc', entries: [] }), /entries must contain/);
  assert.throws(() => site.parseModCatalog({ catalog_format_version: 3, profile: 'record.pc', entries: [catalogEntry()] }), /unsupported catalog_format_version/);
  assert.throws(() => site.parseModCatalog({ catalog_format_version: 2, profile: 'other', entries: [catalogEntry()] }), /profile/);
});

test('build arguments keep backward compatibility and reject unknown options', () => {
  assert.deepEqual(site.parseArguments([]), { catalogPath: null, outArg: undefined });
  assert.deepEqual(site.parseArguments(['--with-icons', 'dist']), { catalogPath: null, outArg: 'dist' });
  assert.deepEqual(site.parseArguments(['--catalog', 'catalog.json', 'dist']), { catalogPath: 'catalog.json', outArg: 'dist' });
  assert.deepEqual(site.parseArguments(['--catalog=catalog.json']), { catalogPath: 'catalog.json', outArg: undefined });
  assert.throws(() => site.parseArguments(['--catalog']), /usage:/);
  assert.throws(() => site.parseArguments(['--unknown']), /unknown option/);
  assert.throws(() => site.parseArguments(['one', 'two']), /usage:/);
});

test('build refuses to overwrite the website source directory', () => {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'moon-anchor-source-guard-'));
  try {
    const websiteCopy = path.join(tempDir, 'tools', 'website');
    fs.mkdirSync(websiteCopy, { recursive: true });
    for (const name of ['build-site.cjs', 'landing.html', 'mod-browser.html', 'mod-browser.css']) {
      fs.copyFileSync(path.join(sourceDir, name), path.join(websiteCopy, name));
    }
    const result = childProcess.spawnSync(
      process.execPath,
      [path.join(websiteCopy, 'build-site.cjs'), websiteCopy],
      { encoding: 'utf8' }
    );
    assert.notEqual(result.status, 0, 'build must refuse to replace its own source directory');
    assert.match(String(result.stderr || result.stdout), /website source directory/i);
    assert.deepEqual(
      fs.readdirSync(websiteCopy).sort(),
      ['build-site.cjs', 'landing.html', 'mod-browser.css', 'mod-browser.html'],
      'source must be intact and unmodified'
    );
  } finally {
    fs.rmSync(tempDir, { recursive: true, force: true });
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
      path.join('mods', 'index.html'),
      path.join('mods', 'mod-browser.css'),
    ]) {
      assert.equal(sha256(path.join(first, relative)), sha256(path.join(second, relative)), 'non-deterministic output: ' + relative);
    }
  } finally {
    fs.rmSync(first, { recursive: true, force: true });
    fs.rmSync(second, { recursive: true, force: true });
  }
});
