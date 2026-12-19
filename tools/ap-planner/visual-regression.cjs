#!/usr/bin/env node
'use strict';

// Viewport visual regression check for the AP planner.
// Renders the built planner at 360/768/1440 in a local Edge/Chrome and
// compares an exact PNG hash against the committed baselines.
// Usage: node tools/ap-planner/visual-regression.cjs [--update]
// Skips cleanly when no browser is installed (e.g. Linux CI).

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');
const { pathToFileURL } = require('node:url');

const __dirname_ = __dirname;
const BASELINES = path.join(__dirname_, 'visual-baselines.json');
const WIDTHS = [360, 768, 1440];
const HEIGHT = 1000;
const BROWSERS = [
  process.env.EDGE_PATH,
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe',
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  '/usr/bin/microsoft-edge',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium'
].filter(Boolean);

const browser = BROWSERS.find(candidate => fs.existsSync(candidate));
if (!browser) {
  console.log('visual-regression: SKIP (no Edge/Chrome found; set EDGE_PATH to a browser executable)');
  process.exit(0);
}

function run(command, args, quiet) {
  const result = spawnSync(command, args, {
    stdio: quiet ? 'ignore' : 'inherit',
    encoding: 'utf8'
  });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} exited with ${result.status}`);
}

function sleep(ms) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
}

function waitForFile(file, timeoutMs) {
  const start = Date.now();
  let lastSize = -1;
  while (Date.now() - start < timeoutMs) {
    if (fs.existsSync(file)) {
      const size = fs.statSync(file).size;
      if (size > 0 && size === lastSize) return;
      lastSize = size;
    }
    sleep(100);
  }
  throw new Error(`timed out waiting for ${file}`);
}

const fileUrl = target => pathToFileURL(target).href;

const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ap-planner-visual-'));
try {
  run(process.execPath, [path.join(__dirname_, 'build-site.cjs'), tempDir]);

  const plannerPath = path.join(tempDir, 'AP-PLANNER', 'index.html');
  const wrapper360 = path.join(tempDir, 'preview-360.html');
  fs.writeFileSync(
    wrapper360,
    `<!doctype html><html><body style="margin:0"><iframe src="${fileUrl(plannerPath)}" style="width:360px;height:${HEIGHT}px;border:0" title="360 preview"></iframe></body></html>`
  );

  const update = process.argv.includes('--update');
  const baselines = fs.existsSync(BASELINES) ? JSON.parse(fs.readFileSync(BASELINES, 'utf8')) : {};
  const next = {};
  let failed = false;

  for (const width of WIDTHS) {
    const target = width === 360 ? wrapper360 : plannerPath;
    const shot = path.join(tempDir, `shot-${width}.png`);
    run(browser, [
      '--headless=new',
      '--disable-gpu',
      '--no-first-run',
      '--hide-scrollbars',
      '--run-all-compositor-stages-before-draw',
      '--virtual-time-budget=3000',
      `--user-data-dir=${path.join(tempDir, `profile-${width}`)}`,
      `--window-size=${width},${HEIGHT}`,
      `--screenshot=${shot}`,
      fileUrl(target)
    ], true);
    waitForFile(shot, 20000);
    const hash = crypto.createHash('sha256').update(fs.readFileSync(shot)).digest('hex');
    next[String(width)] = hash;

    if (update) {
      console.log(`UPDATED ${width} ${hash.slice(0, 12)}`);
      continue;
    }
    if (!baselines[String(width)]) {
      console.log(`FAIL ${width}: no baseline (run with --update)`);
      failed = true;
    } else if (baselines[String(width)] !== hash) {
      console.log(`FAIL ${width}: screenshot changed`);
      failed = true;
    } else {
      console.log(`PASS ${width}`);
    }
  }

  if (update) {
    fs.writeFileSync(BASELINES, JSON.stringify(next, null, 2) + '\n');
    console.log('visual-regression: baselines updated');
  } else if (failed) {
    process.exitCode = 1;
  } else {
    console.log('visual-regression: all viewports match');
  }
} finally {
  fs.rmSync(tempDir, { recursive: true, force: true });
}
