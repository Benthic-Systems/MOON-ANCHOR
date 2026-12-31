import {
  buildRenderFrame,
  cameraForSkeleton,
  createCamera,
  createWebGLRenderer,
  parseAtlas,
  parseSkeletonJson,
  rasterizeFrame,
  slotStateAt,
  unpremultiplyPixels,
} from "@benthic-systems/twice";
import { CAPABILITIES, createBackendInfo } from "./contract.js";
import { assertStudioAtlas } from "../library/native-manifest.js";
import { animationPropertyKeys } from "./property-keys.js";
import { createTrackCompositor } from "./track-compositor.js";

const DEFAULT_WIDTH = 512;
const DEFAULT_HEIGHT = 512;
const MAX_TRACKS = 32;

function toPageMap(pages) {
  if (!pages) return new Map();
  if (pages instanceof Map) return new Map(pages);
  return new Map(Object.entries(pages));
}

function pagesForRender(pages, pmaOverride) {
  if (pmaOverride === null) return pages;
  const out = new Map();
  for (const [name, page] of pages) out.set(name, { ...page, pma: pmaOverride });
  return out;
}

function boundsOf(frame) {
  if (!frame) return null;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const drawable of frame.scene.drawables) {
    const positions = drawable.positions;
    for (let index = 0; index < positions.length; index += 2) {
      minX = Math.min(minX, positions[index]);
      maxX = Math.max(maxX, positions[index]);
      minY = Math.min(minY, positions[index + 1]);
      maxY = Math.max(maxY, positions[index + 1]);
    }
  }
  if (!Number.isFinite(minX)) return null;
  return { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
}

/**
 * TWICE v0.1.1 backend.
 *
 * mode "cpu"   - TWICE CPU reference rasterizer; usable in Node.
 * mode "webgl" - TWICE tracked WebGL2 backend; needs a canvas.
 *
 * Multi-track layering is provided by the deterministic track compositor.
 * Its semantics are documented there and are an approximation, not Spine
 * AnimationState parity.
 */
export function createTwiceBackend({ mode = "cpu", canvas = null, width = DEFAULT_WIDTH, height = DEFAULT_HEIGHT } = {}) {
  if (mode !== "cpu" && mode !== "webgl") throw new TypeError('mode must be "cpu" or "webgl"');
  const backendInfo = createBackendInfo({
    id: "twice",
    name: "TWICE v0.1.1 backend",
    capabilities: {
      [CAPABILITIES.TRACKS]: MAX_TRACKS,
      [CAPABILITIES.MIXING]: true,
      [CAPABILITIES.SKIN_COMBINATION]: true,
      [CAPABILITIES.CONSTRAINT_SOLVING]: true,
      [CAPABILITIES.DEFORM_TIMELINES]: true,
      [CAPABILITIES.DRAW_ORDER_TIMELINES]: true,
      [CAPABILITIES.EVENTS]: false,
      [CAPABILITIES.PMA_OVERRIDE]: true,
      [CAPABILITIES.WEBGL]: mode === "webgl",
      [CAPABILITIES.CPU_CAPTURE]: true,
    },
  });

  let disposed = false;
  let skeleton = null;
  let atlas = null;
  let pages = new Map();
  let pageImages = new Map();
  let skinNames = [];
  let compositor = null;
  let composite = null;
  let pose = null;
  let frame = null;
  let lastRender = null;
  let pmaOverride = null;
  let background = [0, 0, 0, 0];
  let gl = null;
  let renderer = null;
  let viewWidth = width;
  let viewHeight = height;
  const camera = createCamera({ width: viewWidth, height: viewHeight });
  let currentId = null;
  let currentCategory = null;
  let currentDisplayName = null;
  let dirty = false;

  function guard() { if (disposed) throw new Error("TWICE backend is disposed"); }
  function requireLoaded() { guard(); if (!skeleton) throw new Error("no character loaded"); }
  function ensureApplied() { if (dirty) apply(); }

  function pickSkins(model) {
    const names = [];
    if (model.skinByName.has("default")) names.push("default");
    else if (model.skins[0]) names.push(model.skins[0].name);
    const body = model.skins.find((skin) => /^body/i.test(skin.name));
    const hair = model.skins.find((skin) => /^hair/i.test(skin.name));
    if (body) names.push(body.name);
    if (hair) names.push(hair.name);
    return [...new Set(names)];
  }

  function pickAnimation(model) {
    return model.animations.find((candidate) => candidate.duration > 0) ?? model.animations[0] ?? null;
  }

  function apply() {
    requireLoaded();
    composite = compositor.apply({ activeSkinName: skinNames[0] ?? "default" });
    pose = composite.pose;
    frame = buildRenderFrame({
      skeleton, atlas, pose,
      animation: composite.animation,
      time: 0,
      skinNames,
      camera,
      width: viewWidth,
      height: viewHeight,
    });
    dirty = false;
    lastRender = null;
    return true;
  }

  function fitCamera() {
    const box = boundsOf(frame);
    if (!box) return false;
    camera.x = box.x + box.width / 2;
    camera.y = box.y + box.height / 2;
    camera.zoom = Math.min(viewWidth / Math.max(box.width, 1e-6), viewHeight / Math.max(box.height, 1e-6)) * 0.92;
    return true;
  }

  function info() {
    if (!skeleton) return null;
    return {
      id: currentId,
      category: currentCategory,
      displayName: currentDisplayName,
      spineVersion: skeleton.meta.spine,
      bones: skeleton.bones.length,
      slots: skeleton.slots.length,
      skins: skeleton.skins.map((skin) => skin.name),
      animations: skeleton.animations.map((candidate) => candidate.name),
      pages: atlas ? atlas.pages.map((page) => page.name) : [],
    };
  }

  return {
    backendInfo: () => backendInfo,
    init: async (canvasElement = null) => {
      guard();
      if (canvasElement) canvas = canvasElement;
      if (canvas) {
        viewWidth = canvas.width || viewWidth;
        viewHeight = canvas.height || viewHeight;
        camera.width = viewWidth;
        camera.height = viewHeight;
      }
      if (mode === "webgl") {
        if (!canvas) throw new Error("webgl mode requires a canvas");
        gl = canvas.getContext("webgl2", { alpha: true, antialias: false, premultipliedAlpha: true });
        if (!gl) throw new Error("WebGL2 is not available");
      }
      return true;
    },
    load: async (source) => {
      guard();
      if (!source || !source.skeletonJson || typeof source.atlasText !== "string") {
        throw new TypeError("CharacterSource requires skeletonJson and atlasText");
      }
      const nextSkeleton = parseSkeletonJson(source.skeletonJson);
      const nextAtlas = assertStudioAtlas(parseAtlas(source.atlasText));
      if (!nextSkeleton.ok) throw new Error("TWICE rejected the skeleton with " + (nextSkeleton.summary.error ?? 0) + " error(s)");
      const nextPages = toPageMap(source.pages);
      skinNames = pickSkins(nextSkeleton);
      const nextAnimation = pickAnimation(nextSkeleton);
      if (renderer) { renderer.dispose(); renderer = null; }
      skeleton = nextSkeleton;
      atlas = nextAtlas;
      pages = nextPages;
      pageImages = new Map(nextPages);
      compositor = createTrackCompositor({ skeleton, maxTracks: MAX_TRACKS });
      if (nextAnimation) compositor.setTrack(0, nextAnimation.name, { loop: true });
      currentId = source.id ?? null;
      currentCategory = source.category ?? null;
      currentDisplayName = source.displayName ?? null;
      lastRender = null;
      camera.zoom = 1; camera.x = 0; camera.y = 0;
      Object.assign(camera, cameraForSkeleton(skeleton.meta, { width: viewWidth, height: viewHeight }));
      if (mode === "webgl") renderer = createWebGLRenderer({ gl, atlas, images: Object.fromEntries(pageImages) });
      apply();
      fitCamera();
      apply();
      return info();
    },
    unload: () => {
      guard();
      if (renderer) { renderer.dispose(); renderer = null; }
      skeleton = null; atlas = null; pose = null; frame = null; lastRender = null; composite = null; compositor = null;
      pages = new Map(); pageImages = new Map(); skinNames = [];
      currentId = null; currentCategory = null; currentDisplayName = null;
    },
    info,
    skins: () => { requireLoaded(); return skeleton.skins.map((skin) => skin.name); },
    setSkins: (names) => {
      requireLoaded();
      const requested = Array.isArray(names) && names.length ? names : ["default"];
      const valid = requested.filter((name) => skeleton.skinByName.has(name));
      const fallback = skeleton.skinByName.has("default") ? ["default"] : skeleton.skins[0] ? [skeleton.skins[0].name] : [];
      skinNames = valid.length ? valid : fallback;
      apply();
      return [...skinNames];
    },
    animations: () => { requireLoaded(); return skeleton.animations.map((candidate) => candidate.name); },
    duration: (name) => {
      requireLoaded();
      const found = skeleton.animationByName.get(name);
      if (!found) throw new Error("unknown animation " + name);
      return found.duration;
    },
    setTrack: (track, name, options = {}) => {
      requireLoaded();
      const ok = compositor.setTrack(track, name, options);
      if (ok) apply();
      return ok;
    },
    clearTrack: (track) => {
      requireLoaded();
      const ok = compositor.clearTrack(track);
      if (ok) apply();
      return ok;
    },
    setEmpty: (track, mixDuration = 0) => {
      requireLoaded();
      const ok = compositor.setEmpty(track, mixDuration);
      if (ok) apply();
      return ok;
    },
    clearTracks: () => {
      requireLoaded();
      compositor.clearTracks();
      apply();
    },
    setTimeScale: (value) => {
      requireLoaded();
      return compositor.setTimeScale(value);
    },
    update: (dt) => {
      requireLoaded();
      compositor.update(dt);
      dirty = true;
      return compositor.entry(0)?.time ?? 0;
    },
    apply,
    entry: (track) => {
      requireLoaded();
      return compositor.entry(track);
    },
    setTrackTime: (track, seconds) => {
      requireLoaded();
      const value = compositor.setTrackTime(track, seconds);
      if (value !== false) apply();
      return value;
    },
    propertyKeys: (name) => {
      requireLoaded();
      return animationPropertyKeys(skeleton, name);
    },
    slots: () => {
      requireLoaded();
      ensureApplied();
      const animation = composite ? composite.animation : null;
      return skeleton.slots.map((slot) => {
        const state = slotStateAt(slot, animation, 0);
        return {
          name: slot.name,
          attachment: state.attachmentName,
          alpha: state.color.a,
          visible: Boolean(frame && frame.scene.drawables.some((drawable) => drawable.slotName === slot.name)),
        };
      });
    },
    bones: () => {
      requireLoaded();
      ensureApplied();
      return pose.world.map((world, index) => ({
        index, name: pose.bones[index].name,
        a: world.a, b: world.b, c: world.c, d: world.d,
        worldX: world.tx, worldY: world.ty,
      }));
    },
    bounds: () => { requireLoaded(); ensureApplied(); return boundsOf(frame); },
    fit: () => { requireLoaded(); ensureApplied(); return fitCamera(); },
    zoom: (factor) => {
      camera.zoom = Math.min(1e4, Math.max(1e-4, camera.zoom * (Number(factor) || 1)));
      return camera.zoom;
    },
    pan: (dx, dy) => {
      camera.x -= (Number(dx) || 0) / camera.zoom;
      camera.y += (Number(dy) || 0) / camera.zoom;
      return { x: camera.x, y: camera.y };
    },
    resize: (nextWidth, nextHeight) => {
      viewWidth = Math.max(1, Math.round(nextWidth));
      viewHeight = Math.max(1, Math.round(nextHeight));
      camera.width = viewWidth;
      camera.height = viewHeight;
      if (canvas) { canvas.width = viewWidth; canvas.height = viewHeight; }
      lastRender = null;
      return { width: viewWidth, height: viewHeight };
    },
    setPma: (enabled) => {
      pmaOverride = Boolean(enabled);
      lastRender = null;
      if (mode === "webgl" && renderer) {
        for (const [name, image] of pageImages) renderer.uploadPage(name, image, { pma: pmaOverride });
      }
      return pmaOverride;
    },
    setBackground: (rgba) => { background = Array.isArray(rgba) ? rgba.slice(0, 4) : [0, 0, 0, 0]; lastRender = null; return background; },
    render: () => {
      requireLoaded();
      ensureApplied();
      if (mode === "cpu") {
        const options = { pages: pagesForRender(pages, pmaOverride) };
        if (background[3] > 0) options.background = background;
        lastRender = rasterizeFrame(frame, options);
        return { mode, stats: lastRender.stats ?? null };
      }
      const result = renderer.render(frame, { clearColor: background, width: viewWidth, height: viewHeight });
      lastRender = null;
      return { mode, ...result };
    },
    capture: () => {
      requireLoaded();
      ensureApplied();
      if (mode === "cpu") {
        if (!lastRender) {
          const options = { pages: pagesForRender(pages, pmaOverride) };
          if (background[3] > 0) options.background = background;
          lastRender = rasterizeFrame(frame, options);
        }
        return { width: lastRender.width, height: lastRender.height, data: new Uint8ClampedArray(unpremultiplyPixels(lastRender.pixels)) };
      }
      const pixels = renderer.readPixels({ width: viewWidth, height: viewHeight, flipY: true });
      return { width: pixels.width, height: pixels.height, data: new Uint8ClampedArray(unpremultiplyPixels(pixels.data)) };
    },
    stats: () => {
      if (!disposed && skeleton && dirty) ensureApplied();
      const base = compositor ? compositor.entry(0) : null;
      return {
        mode,
        animation: base ? base.name : null,
        time: base ? base.time : 0,
        duration: base ? base.duration : 0,
        skins: [...skinNames],
        tracks: compositor ? compositor.tracks() : [],
        drawables: frame ? frame.stats.drawables : 0,
        drawCalls: frame ? frame.stats.drawCalls : 0,
        resources: renderer ? renderer.resourceStats() : { total: 0 },
        camera: { x: camera.x, y: camera.y, zoom: camera.zoom, width: camera.width, height: camera.height },
      };
    },
    diagnostics: () => ({
      backend: backendInfo,
      // frame-derived fields are refreshed lazily
      ...(disposed || !skeleton || !dirty ? {} : (ensureApplied(), {})),
      model: skeleton ? skeleton.summary : null,
      render: frame ? frame.diagnostics.summary() : null,
      pose: pose ? pose.diagnostics.slice(0, 50) : [],
      renderEntries: frame ? frame.diagnostics.entries.slice(0, 100) : [],
    }),
    dispose: () => {
      if (disposed) return;
      if (renderer) { renderer.dispose(); renderer = null; }
      skeleton = null; atlas = null; pose = null; frame = null; lastRender = null; composite = null; compositor = null;
      pages = new Map(); pageImages = new Map(); gl = null; disposed = true;
    },
  };
}
