/**
 * World (Y up, Spine units) to clip space. The default camera centers world
 * (0,0) in the viewport and uses one world unit per screen pixel.
 *
 *   screenX = (worldX - x) * zoom + width / 2
 *   screenY = height / 2 - (worldY - y) * zoom
 *   clip    = (screenX / width * 2 - 1, 1 - screenY / height * 2)
 */
export function createCamera({ x = 0, y = 0, zoom = 1, width = 1, height = 1 } = {}) {
  if (!(width > 0) || !(height > 0)) throw new Error("Camera viewport must be positive.");
  if (!(zoom > 0)) throw new Error("Camera zoom must be positive.");
  return { x, y, zoom, width, height };
}

export function worldToScreen(camera, wx, wy) {
  return {
    x: (wx - camera.x) * camera.zoom + camera.width / 2,
    y: camera.height / 2 - (wy - camera.y) * camera.zoom,
  };
}

export function screenToWorld(camera, sx, sy) {
  return {
    x: (sx - camera.width / 2) / camera.zoom + camera.x,
    y: (camera.height / 2 - sy) / camera.zoom + camera.y,
  };
}

export function worldToClip(camera, wx, wy) {
  return {
    x: ((wx - camera.x) * camera.zoom * 2) / camera.width,
    y: ((wy - camera.y) * camera.zoom * 2) / camera.height,
  };
}

/**
 * Uniform vec4 for the vertex shader: clip = position * xy + zw.
 */
export function projectionUniform(camera) {
  return [
    (2 * camera.zoom) / camera.width,
    (2 * camera.zoom) / camera.height,
    (-2 * camera.zoom * camera.x) / camera.width,
    (-2 * camera.zoom * camera.y) / camera.height,
  ];
}

/**
 * Fit the skeleton metadata rectangle into the viewport. The metadata x/y is
 * treated as the lower-left of the intended framing box; this is a preview
 * convention, not a runtime parity claim.
 */
export function cameraForSkeleton(meta, { width, height } = {}) {
  const vw = width ?? meta.width ?? 1;
  const vh = height ?? meta.height ?? 1;
  const boxWidth = meta.width > 0 ? meta.width : vw;
  const boxHeight = meta.height > 0 ? meta.height : vh;
  const zoom = Math.min(vw / boxWidth, vh / boxHeight) || 1;
  return createCamera({
    x: (meta.x || 0) + boxWidth / 2,
    y: (meta.y || 0) + boxHeight / 2,
    zoom,
    width: vw,
    height: vh,
  });
}