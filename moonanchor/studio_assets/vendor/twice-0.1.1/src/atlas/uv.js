/**
 * UV mapping between the original region image and the packed atlas page.
 *
 * Model UV convention: u to the right, v upward, (0,0) at the bottom-left of
 * the original (untrimmed) region image. This matches Spine attachment UVs.
 *
 * Atlas page convention: Y-down pixels from the top-left.
 *
 * Texture sampling convention: by default the page image is uploaded without
 * flipping rows, so texture v=0 samples the top row. Use
 * `textureVOrigin: "bottom-left"` if the consumer flips the image on upload.
 */
export const TEXTURE_V_ORIGIN = Object.freeze({
  TOP_LEFT: "top-left",
  BOTTOM_LEFT: "bottom-left",
});

export function regionUvToPageUv(region, u, v, { textureVOrigin = TEXTURE_V_ORIGIN.TOP_LEFT } = {}) {
  if (!region) throw new Error("region is required");
  if (!Number.isFinite(region.pageWidth) || !Number.isFinite(region.pageHeight) || region.pageWidth <= 0 || region.pageHeight <= 0) {
    throw new Error("region has no valid page size");
  }
  if (!Number.isFinite(region.originalWidth) || !Number.isFinite(region.originalHeight) || region.originalWidth <= 0 || region.originalHeight <= 0) {
    throw new Error("region has no valid original size");
  }
  if (!Number.isFinite(u) || !Number.isFinite(v)) throw new Error("u and v must be finite");

  const imageX = u * region.originalWidth;
  const imageY = v * region.originalHeight;

  let pageX;
  let pageY;
  if (region.rotation === 0) {
    pageX = region.x + (imageX - region.offsetX);
    pageY = region.y + region.offsetY + region.height - imageY;
  } else if (region.rotation === 90) {
    pageX = region.x + region.height - (imageY - region.offsetY);
    pageY = region.y + region.width - (imageX - region.offsetX);
  } else if (region.rotation === 180) {
    // 180 degrees from the stored 0-degree placement: mirror X, keep Y.
    pageX = region.x + region.width - (imageX - region.offsetX);
    pageY = region.y + (imageY - region.offsetY);
  } else if (region.rotation === 270) {
    pageX = region.x + (imageY - region.offsetY);
    pageY = region.y + (imageX - region.offsetX);
  } else {
    throw new Error(`Unsupported atlas rotation: ${region.rotation}`);
  }

  const pageUTop = pageX / region.pageWidth;
  const pageVTop = pageY / region.pageHeight;
  const pageV = textureVOrigin === TEXTURE_V_ORIGIN.BOTTOM_LEFT ? 1 - pageVTop : pageVTop;
  return { u: pageUTop, v: pageV, pageX, pageY, page: region.page };
}

export function regionCornersToPageUv(region, options = {}) {
  return [
    { corner: "bottom-left", u: 0, v: 0 },
    { corner: "bottom-right", u: 1, v: 0 },
    { corner: "top-right", u: 1, v: 1 },
    { corner: "top-left", u: 0, v: 1 },
  ].map((corner) => ({ ...corner, ...regionUvToPageUv(region, corner.u, corner.v, options) }));
}