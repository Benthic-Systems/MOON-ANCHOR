import { createCamera } from "./camera.js";
import { buildBatches } from "./batching.js";
import { createRenderDiagnostics } from "./diagnostics.js";
import { buildScene } from "./scene.js";

/**
 * One deterministic render frame: scene + packed GPU-ready batches.
 * `pose` may be supplied to render an already solved pose; in that case
 * animation sampling and constraint solving are skipped.
 */
export function buildRenderFrame({
  skeleton,
  atlas,
  animation = null,
  time = 0,
  skinName = "default",
  skinNames = null,
  pose = null,
  camera = null,
  width = null,
  height = null,
  applyPoseConstraints = true,
  pathTolerance = undefined,
  textureVOrigin = "top-left",
  visibleSlots = null,
  diagnostics = null,
  degenerateDiagnostics = null,
}) {
  const viewWidth = width ?? camera?.width ?? skeleton.meta.width ?? 1;
  const viewHeight = height ?? camera?.height ?? skeleton.meta.height ?? 1;
  const viewCamera = camera ?? createCamera({ width: viewWidth, height: viewHeight });
  const diag = diagnostics ?? createRenderDiagnostics();
  const scene = buildScene({
    skeleton,
    atlas,
    animation,
    time,
    skinName,
    skinNames,
    pose,
    applyPoseConstraints,
    pathTolerance,
    textureVOrigin,
    visibleSlots,
    diagnostics: diag,
    degenerateDiagnostics,
  });
  const batches = buildBatches({ drawables: scene.drawables, clips: scene.clips });
  return {
    camera: viewCamera,
    width: viewWidth,
    height: viewHeight,
    scene,
    batches,
    diagnostics: diag,
    stats: {
      ...scene.stats,
      ...batches.stats,
      clips: scene.clips.length,
    },
  };
}