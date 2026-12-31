import { createTwiceBackend } from "../backends/twice-backend.js";
import { inspectInputs, issueText, MAX_VISIBLE_ISSUES } from "./health.js";

const element = (id) => document.getElementById(id);
const canvas = element("frame");
const context = canvas.getContext("2d");
const status = element("status");
const play = element("play");
const time = element("time");
const animation = element("animation");
const capture = element("capture");
const backend = createTwiceBackend({ mode: "cpu", width: canvas.width, height: canvas.height });
const urls = new Set();
let playing = false;
let closed = false;
let frameId = 0;
let lastTime = 0;
let lastRender = 0;
let totalPixels = 0;
let inputIssues = [];
let healthSignature = "";

function showHealth(renderIssues = []) {
  const issues = [...inputIssues, ...renderIssues];
  const signature = JSON.stringify(issues.map((issue) => [issue.severity, issueText(issue)]));
  if (signature === healthSignature) return;
  healthSignature = signature;
  const list = element("issues");
  list.replaceChildren();
  for (const issue of issues.slice(0, MAX_VISIBLE_ISSUES)) {
    const item = document.createElement("li");
    item.textContent = issue.severity + " · " + issueText(issue);
    list.append(item);
  }
  if (issues.length > MAX_VISIBLE_ISSUES) {
    const item = document.createElement("li");
    item.textContent = (issues.length - MAX_VISIBLE_ISSUES) + " additional diagnostics omitted.";
    list.append(item);
  }
  element("issue-count").textContent = "(" + issues.length + ")";
  if (issues.length) element("health").open = true;
}

async function get(url, method = "GET") {
  const response = await fetch(new URL(url, location.href), { method, cache: "no-store" });
  if (!response.ok) throw new Error("A selected input is unavailable.");
  return response;
}

function draw() {
  backend.render();
  const frame = backend.capture();
  context.putImageData(new ImageData(frame.data, frame.width, frame.height), 0, 0);
  showHealth(backend.diagnostics().renderEntries);
  const entry = backend.entry(0);
  const seconds = entry?.time ?? 0;
  time.value = String(seconds);
  element("seconds").textContent = seconds.toFixed(2) + " s";
}

function pause() {
  playing = false;
  lastTime = 0;
  play.textContent = "Play";
  if (frameId) cancelAnimationFrame(frameId);
  frameId = 0;
}

function tick(now) {
  if (!playing || closed) return;
  if (!lastTime) lastTime = now;
  if (now - lastRender >= 66) {
    backend.update(Math.min((now - lastTime) / 1000, .1));
    backend.apply();
    draw();
    lastTime = now;
    lastRender = now;
  }
  frameId = requestAnimationFrame(tick);
}

function release() {
  if (closed) return;
  closed = true;
  pause();
  backend.dispose();
  for (const url of urls) URL.revokeObjectURL(url);
  urls.clear();
  context.clearRect(0, 0, canvas.width, canvas.height);
  for (const control of [play, time, animation, capture]) control.disabled = true;
}

async function closePreview() {
  release();
  status.textContent = "Preview closed.";
  element("close").disabled = true;
  try { await get("../close", "POST"); } catch { /* server may already be closed */ }
}

// Browser JPEG decoders may apply EXIF orientation even when imageOrientation
// is "none". Use only an ephemeral view of the encoded texture with EXIF
// APP1 segments omitted. Original selected bytes and the atlas remain intact.
async function atlasDecodeBlob(blob) {
  if (blob.type !== "image/jpeg") return blob;
  const bytes = new Uint8Array(await blob.arrayBuffer());
  if (bytes[0] !== 0xff || bytes[1] !== 0xd8) {
    throw new Error("Invalid selected JPEG header.");
  }
  // At most one bounded decode copy, even with many tiny metadata segments.
  let cleaned;
  let used = 0;
  let start = 0;
  let pos = 2;
  while (pos < bytes.length) {
    const markerStart = pos;
    if (bytes[pos++] !== 0xff) throw new Error("Invalid selected JPEG header.");
    while (bytes[pos] === 0xff) pos++;
    const marker = bytes[pos++];
    if (marker === 0xda || marker === 0xd9) break; // image data or end
    if (pos + 2 > bytes.length) throw new Error("Incomplete selected JPEG header.");
    const length = bytes[pos] * 256 + bytes[pos + 1];
    const end = pos + length;
    if (length < 2 || end > bytes.length) throw new Error("Incomplete selected JPEG header.");
    const isExif = marker === 0xe1 && length >= 8
      && bytes[pos + 2] === 0x45 && bytes[pos + 3] === 0x78
      && bytes[pos + 4] === 0x69 && bytes[pos + 5] === 0x66
      && bytes[pos + 6] === 0 && bytes[pos + 7] === 0;
    if (isExif) {
      if (!cleaned) cleaned = new Uint8Array(bytes.length);
      cleaned.set(bytes.subarray(start, markerStart), used);
      used += markerStart - start;
      start = end;
    }
    pos = end;
  }
  if (!cleaned) return blob;
  cleaned.set(bytes.subarray(start), used);
  used += bytes.length - start;
  return new Blob([cleaned.subarray(0, used)], { type: "image/jpeg" });
}

async function decodePage(page) {
  const [width, height] = page.dimensions ?? [];
  if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height)
      || width <= 0 || height <= 0 || width > 4096 || height > 4096
      || totalPixels + width * height > 4096 * 4096) {
    throw new Error("Selected images exceed the preview pixel limit.");
  }
  totalPixels += width * height;
  const response = await get(page.url);
  const blob = await atlasDecodeBlob(await response.blob());
  const image = await createImageBitmap(blob, { imageOrientation: "none" });
  let surface;
  try {
    if (image.width !== width || image.height !== height) {
      throw new Error("Decoded image dimensions differ from the selected header.");
    }
    surface = document.createElement("canvas");
    surface.width = image.width;
    surface.height = image.height;
    const ctx = surface.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(image, 0, 0);
    const data = ctx.getImageData(0, 0, image.width, image.height).data;
    return { width: image.width, height: image.height, data, pma: false };
  } finally {
    image.close();
    if (surface) { surface.width = 0; surface.height = 0; }
  }
}

async function load() {
  const manifest = await (await get("../input/manifest")).json();
  const skeletonJson = await (await get(manifest.skeleton)).json();
  const atlasText = await (await get(manifest.atlas)).text();
  const selected = new Map(manifest.pages.map((page) => [page.name, page]));
  const inspection = inspectInputs(skeletonJson, atlasText, manifest.pages);
  inputIssues = inspection.issues;
  showHealth();
  if (!inspection.valid) {
    const first = inputIssues.find((issue) => issue.severity === "error");
    throw new Error(first.message + " Review Preview health, then reopen with corrected files.");
  }
  const names = inspection.names;
  const pages = new Map();
  for (const name of names) pages.set(name, await decodePage(selected.get(name)));
  if (closed) return;
  await backend.init();
  if (closed) return;
  const info = await backend.load({ id: "selected", skeletonJson, atlasText, pages });
  if (closed) return;
  for (const name of info.animations) animation.add(new Option(name, name));
  const hasAnimation = info.animations.length > 0;
  animation.disabled = !hasAnimation;
  play.disabled = !hasAnimation;
  time.disabled = !hasAnimation;
  capture.disabled = false;
  if (hasAnimation) {
    backend.setTrack(0, info.animations[0], { loop: true });
    time.max = String(backend.duration(info.animations[0]));
  }
  draw();
  const hasIssues = inputIssues.length || backend.diagnostics().renderEntries.length;
  status.textContent = (hasIssues ? "Preview has diagnostics · " : "Ready · ")
    + info.bones + " bones · Spine " + info.spineVersion + " · read-only";
  document.body.dataset.ready = "true";
}

play.onclick = () => {
  if (playing) { pause(); return; }
  playing = true;
  play.textContent = "Pause";
  frameId = requestAnimationFrame(tick);
};
animation.onchange = () => {
  pause();
  backend.setTrack(0, animation.value, { loop: true });
  time.max = String(backend.duration(animation.value));
  backend.setTrackTime(0, 0);
  draw();
};
time.oninput = () => {
  pause();
  backend.setTrackTime(0, Number(time.value));
  draw();
};
capture.onclick = () => {
  draw();
  canvas.toBlob((blob) => {
    if (!blob || closed) return;
    const url = URL.createObjectURL(blob);
    urls.add(url);
    const link = document.createElement("a");
    link.href = url;
    link.download = "studio-preview.png";
    link.click();
    setTimeout(() => { URL.revokeObjectURL(url); urls.delete(url); }, 1000);
  }, "image/png");
};
element("close").onclick = closePreview;
window.addEventListener("pagehide", () => {
  release();
  fetch(new URL("../close", location.href), { method: "POST", keepalive: true }).catch(() => {});
});
load().catch((error) => {
  if (closed) return;
  release();
  status.textContent = error.message || "Could not load the selected files.";
  element("health").open = true;
  document.body.dataset.ready = "error";
});
