/**
 * MOON ANCHOR Character Studio backend contract.
 *
 * The Studio UI talks to a renderer only through this interface. Renderer
 * implementations live behind it:
 *   - TwiceBackend (public, MIT) - the TWICE v0.1.1 adapter.
 *   - SpineRuntimeBackend (private reference only) - the official runtime
 *     wrapper used for local compatibility comparison; never distributed.
 *
 * The contract is renderer-neutral. It must not import TWICE, the official
 * runtime, or any browser-only API at module scope.
 *
 * Semantics:
 * - load(source) replaces the current character. On failure the previous
 *   character remains loaded and the error is reported.
 * - Track 0 is the base animation. Higher tracks are optional and limited by
 *   capabilities.tracks.
 * - update(dt) advances track time; apply() solves the pose and builds a
 *   frame; render() draws it; capture() reads the last rendered frame.
 * - Scrubbing (setTrackTime + apply) is deterministic: the same track times
 *   always produce the same pose.
 * - dispose() releases every resource it owns; stats().resources.total must
 *   then be 0 when the backend reports resources.
 */

export const CONTRACT_VERSION = 1;

/** Capability keys. Values are backend-specific (boolean or number). */
export const CAPABILITIES = Object.freeze({
  TRACKS: "tracks",                 // number of simultaneous tracks (>= 1)
  MIXING: "mixing",                 // cross-fade / empty-animation support
  SKIN_COMBINATION: "skinCombination",
  CONSTRAINT_SOLVING: "constraintSolving",
  DEFORM_TIMELINES: "deformTimelines",
  DRAW_ORDER_TIMELINES: "drawOrderTimelines",
  EVENTS: "events",
  PMA_OVERRIDE: "pmaOverride",
  WEBGL: "webgl",                   // renders into a canvas
  CPU_CAPTURE: "cpuCapture",        // capture() returns raw RGBA
  PNG_CAPTURE: "pngCapture",        // capture() returns a PNG Blob
});

/** Every backend must provide these methods. */
export const REQUIRED_METHODS = Object.freeze([
  "init", "dispose", "backendInfo",
  "load", "unload", "info",
  "skins", "setSkins", "animations", "duration",
  "setTrack", "clearTrack", "setEmpty", "clearTracks",
  "setTimeScale", "update", "apply", "entry", "setTrackTime",
  "propertyKeys", "slots", "bones", "bounds",
  "fit", "zoom", "pan", "resize", "setPma", "setBackground", "render", "capture",
  "stats", "diagnostics",
]);

/** Optional methods; callers must feature-detect them. */
export const OPTIONAL_METHODS = Object.freeze(["capturePng", "setVisibleSlots"]);

/**
 * @typedef {Object} CharacterSource
 * @property {string} id
 * @property {string} [category]
 * @property {string} [displayName]
 * @property {object|string} skeletonJson  Native Spine 3.8.99 JSON.
 * @property {string} atlasText
 * @property {Map<string, any>|Object<string, any>} pages Page name to image source or {width,height,data,pma}.
 * @property {object} [provenance]
 */

/**
 * @typedef {Object} TrackEntry
 * @property {string} name
 * @property {number} time
 * @property {number} duration
 * @property {boolean} loop
 * @property {number} mixDuration
 * @property {number} weight
 */

/**
 * @typedef {Object} SlotInfo
 * @property {string} name
 * @property {string|null} attachment
 * @property {number} [alpha]
 * @property {boolean} visible
 */

/**
 * @typedef {Object} BoneInfo
 * @property {number} index
 * @property {string} name
 * @property {number} a
 * @property {number} b
 * @property {number} c
 * @property {number} d
 * @property {number} worldX
 * @property {number} worldY
 */

/**
 * @typedef {Object} Bounds
 * @property {number} x
 * @property {number} y
 * @property {number} width
 * @property {number} height
 */

/**
 * @typedef {Object} CaptureResult
 * @property {number} width
 * @property {number} height
 * @property {Uint8ClampedArray|Uint8Array} data Straight-alpha RGBA.
 */

export function createBackendInfo({ id, name, contractVersion = CONTRACT_VERSION, capabilities = {} }) {
  if (!id || typeof id !== "string") throw new TypeError("backend id is required");
  const caps = { [CAPABILITIES.TRACKS]: 1, ...capabilities };
  if (!Number.isInteger(caps[CAPABILITIES.TRACKS]) || caps[CAPABILITIES.TRACKS] < 1) {
    throw new TypeError("capabilities.tracks must be an integer >= 1");
  }
  return Object.freeze({ id, name: name ?? id, contractVersion, capabilities: Object.freeze(caps) });
}

export function assertBackend(backend, { require = REQUIRED_METHODS } = {}) {
  if (!backend || typeof backend !== "object") throw new TypeError("backend must be an object");
  const missing = require.filter((method) => typeof backend[method] !== "function");
  if (missing.length) throw new TypeError("backend is missing methods: " + missing.join(", "));
  if (!backend.backendInfo || typeof backend.backendInfo !== "function") throw new TypeError("backend.backendInfo is required");
  const info = backend.backendInfo();
  if (!info || info.contractVersion !== CONTRACT_VERSION) {
    throw new TypeError("backend contract version mismatch: expected " + CONTRACT_VERSION + ", got " + (info && info.contractVersion));
  }
  return backend;
}

export function notImplemented(method, backendId = "backend") {
  const error = new Error(backendId + ": " + method + " is not implemented");
  error.code = "BACKEND_NOT_IMPLEMENTED";
  return error;
}
