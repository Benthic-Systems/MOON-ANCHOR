function filterName(value) {
  const normalized = String(value || "linear").trim().toLowerCase();
  if (normalized.startsWith("nearest")) return "NEAREST";
  return "LINEAR";
}

/**
 * Create one RGBA texture for an atlas page. `image` is either a browser image
 * source or { width, height, data } raw RGBA bytes.
 * Rows are uploaded top-down: page UVs use a top-left origin.
 */
export function createPageTexture(gl, tracker, { image, pma = false, filterMin = "linear", filterMag = "linear" }) {
  const isRaw = Boolean(image && typeof image === "object" && image.data && (image.data instanceof Uint8ClampedArray || image.data instanceof Uint8Array));
  const texture = gl.createTexture();
  const resourceId = tracker.track("texture", texture);
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl[filterName(filterMin)]);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl[filterName(filterMag)]);
  if (isRaw) {
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, image.width, image.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, image.data);
  } else {
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
  }
  const error = gl.getError();
  if (error !== gl.NO_ERROR) throw new Error(`Texture upload failed with WebGL error ${error}.`);
  return { texture, resourceId, pma, filterMin: filterName(filterMin), filterMag: filterName(filterMag) };
}