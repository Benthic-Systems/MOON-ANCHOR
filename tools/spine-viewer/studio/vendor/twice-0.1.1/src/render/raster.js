import { worldToScreen } from "./camera.js";
import { VERTEX_FLOATS } from "./batching.js";
import { blendPremultiplied } from "./blend.js";
import { toByte } from "./color.js";

/** Nonzero winding number of a point against a polygon. */
export function windingNumber(x, y, polygon) {
  let winding = 0;
  const count = polygon.length / 2;
  for (let index = 0; index < count; index += 1) {
    const next = (index + 1) % count;
    const x1 = polygon[index * 2];
    const y1 = polygon[index * 2 + 1];
    const x2 = polygon[next * 2];
    const y2 = polygon[next * 2 + 1];
    const side = (x2 - x1) * (y - y1) - (x - x1) * (y2 - y1);
    if (y1 <= y) {
      if (y2 > y && side > 0) winding += 1;
    } else if (y2 <= y && side < 0) winding -= 1;
  }
  return winding;
}

function sampleNearest(page, u, v) {
  const x = Math.min(page.width - 1, Math.max(0, Math.floor(u * page.width)));
  const y = Math.min(page.height - 1, Math.max(0, Math.floor(v * page.height)));
  const index = (y * page.width + x) * 4;
  return [page.data[index] / 255, page.data[index + 1] / 255, page.data[index + 2] / 255, page.data[index + 3] / 255];
}

function sampleBilinear(page, u, v) {
  const fx = u * page.width - 0.5;
  const fy = v * page.height - 0.5;
  const x0 = Math.floor(fx);
  const y0 = Math.floor(fy);
  const tx = fx - x0;
  const ty = fy - y0;
  const fetch = (x, y) => {
    const cx = Math.min(page.width - 1, Math.max(0, x));
    const cy = Math.min(page.height - 1, Math.max(0, y));
    const index = (cy * page.width + cx) * 4;
    return [page.data[index] / 255, page.data[index + 1] / 255, page.data[index + 2] / 255, page.data[index + 3] / 255];
  };
  const c00 = fetch(x0, y0);
  const c10 = fetch(x0 + 1, y0);
  const c01 = fetch(x0, y0 + 1);
  const c11 = fetch(x0 + 1, y0 + 1);
  const out = [0, 0, 0, 0];
  for (let channel = 0; channel < 4; channel += 1) {
    const top = c00[channel] + (c10[channel] - c00[channel]) * tx;
    const bottom = c01[channel] + (c11[channel] - c01[channel]) * tx;
    out[channel] = top + (bottom - top) * ty;
  }
  return out;
}

function edge(ax, ay, bx, by, px, py) {
  return (bx - ax) * (py - ay) - (by - ay) * (px - ax);
}

function isTopLeft(ax, ay, bx, by) {
  // Y-down screen space; consistent for both triangles sharing an edge.
  return ay < by || (ay === by && ax > bx);
}

/**
 * Software reference rasterizer for the same packed frame the WebGL backend
 * consumes. It is a test oracle, not a performance path: it implements the
 * documented pipeline (premultiplied blending, nonzero clipping, page UVs)
 * with deterministic pixel-center sampling.
 */
export function rasterizeFrame(frame, { pages, filter = "nearest", background = { r: 0, g: 0, b: 0, a: 0 } } = {}) {
  if (!(pages instanceof Map)) throw new Error("pages must be a Map of page name to { width, height, data, pma }.");
  const { width, height, camera, batches, scene } = frame;
  const framebuffer = new Float64Array(width * height * 4);
  const bgPremultiplied = [background.r * background.a, background.g * background.a, background.b * background.a, background.a];
  for (let pixel = 0; pixel < width * height; pixel += 1) {
    framebuffer.set(bgPremultiplied, pixel * 4);
  }

  const vertices = batches.vertices;
  const indices = batches.indices;
  const activeClips = [];
  const stats = { triangles: 0, fragments: 0, drawn: 0, clipped: 0, missingPages: 0, degenerateTriangles: 0 };
  const sample = filter === "linear" ? sampleBilinear : sampleNearest;

  for (const command of batches.commands) {
    if (command.kind === "clip") { activeClips.push(command.clipIndex); continue; }
    if (command.kind === "unclip") { activeClips.pop(); continue; }
    const page = pages.get(command.pageName);
    if (!page) { stats.missingPages += 1; continue; }
    for (let index = command.start; index < command.start + command.count; index += 3) {
      const ia = indices[index] * VERTEX_FLOATS;
      const ib = indices[index + 1] * VERTEX_FLOATS;
      const ic = indices[index + 2] * VERTEX_FLOATS;
      let p0 = worldToScreen(camera, vertices[ia], vertices[ia + 1]);
      let p1 = worldToScreen(camera, vertices[ib], vertices[ib + 1]);
      let p2 = worldToScreen(camera, vertices[ic], vertices[ic + 1]);
      let a = ia;
      let b = ib;
      let c = ic;
      const area = (p1.x - p0.x) * (p2.y - p0.y) - (p1.y - p0.y) * (p2.x - p0.x);
      if (Math.abs(area) < 1e-12) { stats.degenerateTriangles += 1; continue; }
      if (area < 0) {
        [p1, p2] = [p2, p1];
        [b, c] = [c, b];
      }
      stats.triangles += 1;
      const minX = Math.max(0, Math.floor(Math.min(p0.x, p1.x, p2.x)));
      const maxX = Math.min(width - 1, Math.ceil(Math.max(p0.x, p1.x, p2.x)));
      const minY = Math.max(0, Math.floor(Math.min(p0.y, p1.y, p2.y)));
      const maxY = Math.min(height - 1, Math.ceil(Math.max(p0.y, p1.y, p2.y)));
      for (let y = minY; y <= maxY; y += 1) {
        for (let x = minX; x <= maxX; x += 1) {
          const px = x + 0.5;
          const py = y + 0.5;
          stats.fragments += 1;
          const w0 = edge(p1.x, p1.y, p2.x, p2.y, px, py);
          const w1 = edge(p2.x, p2.y, p0.x, p0.y, px, py);
          const w2 = edge(p0.x, p0.y, p1.x, p1.y, px, py);
          const inside = (weight, ax, ay, bx, by) => weight > 0 || (weight === 0 && isTopLeft(ax, ay, bx, by));
          if (!inside(w0, p1.x, p1.y, p2.x, p2.y) || !inside(w1, p2.x, p2.y, p0.x, p0.y) || !inside(w2, p0.x, p0.y, p1.x, p1.y)) continue;
          const sum = w0 + w1 + w2;
          if (sum === 0) continue;
          const b0 = w0 / sum;
          const b1 = w1 / sum;
          const b2 = w2 / sum;
          const u = vertices[a + 2] * b0 + vertices[b + 2] * b1 + vertices[c + 2] * b2;
          const v = vertices[a + 3] * b0 + vertices[b + 3] * b1 + vertices[c + 3] * b2;
          const light = [0, 1, 2, 3].map((channel) => vertices[a + 4 + channel] * b0 + vertices[b + 4 + channel] * b1 + vertices[c + 4 + channel] * b2);
          const dark = [0, 1, 2, 3].map((channel) => vertices[a + 8 + channel] * b0 + vertices[b + 8 + channel] * b1 + vertices[c + 8 + channel] * b2);
          const worldX = (px - camera.width / 2) / camera.zoom + camera.x;
          const worldY = (camera.height / 2 - py) / camera.zoom + camera.y;
          let clipped = false;
          for (const clipIndex of activeClips) {
            if (windingNumber(worldX, worldY, scene.clips[clipIndex].polygon) === 0) { clipped = true; break; }
          }
          if (clipped) { stats.clipped += 1; continue; }
          const texel = sample(page, u, v);
          const texStraight = page.pma
            ? (texel[3] > 1e-6 ? [texel[0] / texel[3], texel[1] / texel[3], texel[2] / texel[3], texel[3]] : [0, 0, 0, 0])
            : texel;
          // Same convention as the shader: no dark color is zero, so the mix is a plain tint multiply.
          const rgb = [0, 1, 2].map((channel) => dark[channel] + (light[channel] - dark[channel]) * texStraight[channel]);
          const alpha = texStraight[3] * light[3];
          const src = [rgb[0] * alpha, rgb[1] * alpha, rgb[2] * alpha, alpha];
          const offset = (y * width + x) * 4;
          const dst = [framebuffer[offset], framebuffer[offset + 1], framebuffer[offset + 2], framebuffer[offset + 3]];
          const out = blendPremultiplied(command.blend, src, dst);
          framebuffer[offset] = out[0];
          framebuffer[offset + 1] = out[1];
          framebuffer[offset + 2] = out[2];
          framebuffer[offset + 3] = out[3];
          stats.drawn += 1;
        }
      }
    }
  }

  const pixels = new Uint8ClampedArray(width * height * 4);
  for (let pixel = 0; pixel < width * height; pixel += 1) {
    // Raw framebuffer bytes: premultiplied, exactly what gl.readPixels returns.
    pixels[pixel * 4] = toByte(framebuffer[pixel * 4]);
    pixels[pixel * 4 + 1] = toByte(framebuffer[pixel * 4 + 1]);
    pixels[pixel * 4 + 2] = toByte(framebuffer[pixel * 4 + 2]);
    pixels[pixel * 4 + 3] = toByte(framebuffer[pixel * 4 + 3]);
  }
  return { width, height, pixels, stats };
}

/** Convert a premultiplied RGBA byte buffer to straight alpha for image output. */
export function unpremultiplyPixels(pixels) {
  const out = new Uint8ClampedArray(pixels.length);
  for (let index = 0; index < pixels.length; index += 4) {
    const alpha = pixels[index + 3];
    if (alpha === 0) continue;
    out[index] = Math.round((pixels[index] * 255) / alpha);
    out[index + 1] = Math.round((pixels[index + 1] * 255) / alpha);
    out[index + 2] = Math.round((pixels[index + 2] * 255) / alpha);
    out[index + 3] = alpha;
  }
  return out;
}