/**
 * Blend modes from the Spine 3.8 slot model. The render pipeline always emits
 * premultiplied source color, so the WebGL factors below assume that.
 */
export const BLEND_MODES = Object.freeze(["normal", "additive", "multiply", "screen"]);

export const BLEND_STATES = Object.freeze({
  normal: Object.freeze({ src: "ONE", dst: "ONE_MINUS_SRC_ALPHA" }),
  additive: Object.freeze({ src: "ONE", dst: "ONE" }),
  multiply: Object.freeze({ src: "DST_COLOR", dst: "ONE_MINUS_SRC_ALPHA" }),
  screen: Object.freeze({ src: "ONE", dst: "ONE_MINUS_SRC_COLOR" }),
});

export function isBlendModeSupported(mode) {
  return Object.prototype.hasOwnProperty.call(BLEND_STATES, mode);
}

export function blendStateFor(mode) {
  return BLEND_STATES[mode] ?? BLEND_STATES.normal;
}

/**
 * CPU equivalent of the premultiplied GPU blend equation
 * out = src * srcFactor + dst * dstFactor.
 */
export function blendPremultiplied(mode, src, dst) {
  switch (mode) {
    case "additive":
      return [src[0] + dst[0], src[1] + dst[1], src[2] + dst[2], src[3] + dst[3]];
    case "multiply":
      return [
        src[0] * dst[0] + dst[0] * (1 - src[3]),
        src[1] * dst[1] + dst[1] * (1 - src[3]),
        src[2] * dst[2] + dst[2] * (1 - src[3]),
        src[3] * dst[3] + dst[3] * (1 - src[3]),
      ];
    case "screen":
      return [
        src[0] + dst[0] * (1 - src[0]),
        src[1] + dst[1] * (1 - src[1]),
        src[2] + dst[2] * (1 - src[2]),
        src[3] + dst[3] * (1 - src[3]),
      ];
    default:
      return [
        src[0] + dst[0] * (1 - src[3]),
        src[1] + dst[1] * (1 - src[3]),
        src[2] + dst[2] * (1 - src[3]),
        src[3] + dst[3] * (1 - src[3]),
      ];
  }
}