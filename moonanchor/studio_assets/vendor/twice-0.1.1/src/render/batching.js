/**
 * Pack drawables into interleaved vertex buffers and an ordered command list.
 *
 * Vertex layout (12 floats): x, y, u, v, r, g, b, a, darkR, darkG, darkB, darkA
 *
 * Commands are ordered and reference either a clip polygon (fan) or a draw
 * range. Clipping is emitted as clip/unclip pairs so that a stencil buffer
 * using winding increments returns to zero when a clip ends.
 */
export const VERTEX_FLOATS = 12;

function signedArea(points) {
  let area = 0;
  const count = points.length / 2;
  for (let index = 0; index < count; index += 1) {
    const next = (index + 1) % count;
    area += points[index * 2] * points[next * 2 + 1] - points[next * 2] * points[index * 2 + 1];
  }
  return area / 2;
}

export function buildBatches({ drawables, clips }) {
  const vertices = [];
  const indices = [];
  const commands = [];
  const clipVertices = [];
  const clipGeometry = [];
  let activeStack = [];
  let run = null;

  const flush = () => { run = null; };

  const transition = (targetStack) => {
    let common = 0;
    while (common < activeStack.length && common < targetStack.length && activeStack[common] === targetStack[common]) common += 1;
    for (let index = activeStack.length - 1; index >= common; index -= 1) {
      commands.push({ kind: "unclip", clipIndex: activeStack[index], reverse: true });
      flush();
    }
    for (let index = common; index < targetStack.length; index += 1) {
      const clipIndex = targetStack[index];
      if (!clipGeometry[clipIndex]) {
        const polygon = clips[clipIndex].polygon;
        const start = clipVertices.length / 2;
        const count = polygon.length / 2;
        // Normalize to counter-clockwise so the stencil winding contribution is +1.
        const reverse = signedArea(polygon) < 0;
        for (let vertex = 0; vertex < count; vertex += 1) {
          const source = reverse ? count - 1 - vertex : vertex;
          clipVertices.push(polygon[source * 2], polygon[source * 2 + 1]);
        }
        clipGeometry[clipIndex] = { start, count };
      }
      commands.push({ kind: "clip", clipIndex, reverse: false });
      flush();
    }
    activeStack = targetStack.slice();
  };

  for (const drawable of drawables) {
    transition(drawable.clipStack);
    const key = `${drawable.pageName}|${drawable.blend}|${activeStack.join(",")}`;
    if (!run || run.key !== key) {
      run = {
        kind: "draw",
        pageIndex: drawable.pageIndex,
        pageName: drawable.pageName,
        blend: drawable.blend,
        clipDepth: activeStack.length,
        clipStack: activeStack.slice(),
        start: indices.length,
        count: 0,
        key,
      };
      commands.push(run);
    }
    const vertexBase = vertices.length / VERTEX_FLOATS;
    const light = drawable.color;
    // No dark color means plain tinting: mix(0, light, texel) = light * texel.
    const dark = drawable.dark ?? { r: 0, g: 0, b: 0, a: light.a };
    for (let vertex = 0; vertex < drawable.vertexCount; vertex += 1) {
      vertices.push(
        drawable.positions[vertex * 2],
        drawable.positions[vertex * 2 + 1],
        drawable.uvs[vertex * 2],
        drawable.uvs[vertex * 2 + 1],
        light.r, light.g, light.b, light.a,
        dark.r, dark.g, dark.b, dark.a,
      );
    }
    for (const index of drawable.triangles) indices.push(vertexBase + index);
    run.count += drawable.triangles.length;
  }
  transition([]);

  const pages = new Set();
  const blends = new Set();
  let drawCalls = 0;
  let clipCommands = 0;
  for (const command of commands) {
    if (command.kind === "draw") { drawCalls += 1; pages.add(command.pageName); blends.add(command.blend); }
    else clipCommands += 1;
  }

  return {
    vertices: new Float32Array(vertices),
    indices: new Uint32Array(indices),
    clipVertices: new Float32Array(clipVertices),
    clipGeometry,
    commands,
    stats: {
      drawCalls,
      clipCommands,
      vertices: vertices.length / VERTEX_FLOATS,
      triangles: indices.length / 3,
      pages: [...pages],
      blends: [...blends].sort(),
    },
  };
}