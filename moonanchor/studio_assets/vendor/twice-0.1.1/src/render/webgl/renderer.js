import { VERTEX_FLOATS } from "../batching.js";
import { blendStateFor } from "../blend.js";
import { projectionUniform } from "../camera.js";
import { RENDER_CODES } from "../diagnostics.js";
import { ResourceTracker } from "./resources.js";
import { CLIP_FRAGMENT_SHADER, CLIP_VERTEX_SHADER, MESH_FRAGMENT_SHADER, MESH_VERTEX_SHADER } from "./shaders.js";
import { createPageTexture } from "./textures.js";

function compileShader(gl, type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    const log = gl.getShaderInfoLog(shader);
    gl.deleteShader(shader);
    throw new Error(`Shader compilation failed: ${log}`);
  }
  return shader;
}

function createProgram(gl, tracker, vertexSource, fragmentSource, label) {
  const vertex = compileShader(gl, gl.VERTEX_SHADER, vertexSource);
  const fragment = compileShader(gl, gl.FRAGMENT_SHADER, fragmentSource);
  const program = gl.createProgram();
  gl.attachShader(program, vertex);
  gl.attachShader(program, fragment);
  gl.linkProgram(program);
  gl.deleteShader(vertex);
  gl.deleteShader(fragment);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    const log = gl.getProgramInfoLog(program);
    gl.deleteProgram(program);
    throw new Error(`${label} program link failed: ${log}`);
  }
  tracker.track("program", program);
  return program;
}

function configureAttribute(gl, program, name, size, offsetBytes) {
  const location = gl.getAttribLocation(program, name);
  if (location < 0) throw new Error(`Attribute ${name} is not active in the linked program.`);
  gl.enableVertexAttribArray(location);
  gl.vertexAttribPointer(location, size, gl.FLOAT, false, VERTEX_FLOATS * 4, offsetBytes);
  return location;
}

/**
 * WebGL2 backend for the packed render frame. It owns every GPU object it
 * creates through a ResourceTracker; dispose() releases them all.
 */
export function createWebGLRenderer({ gl, atlas = null, images = null } = {}) {
  if (!gl) throw new Error("A WebGL2 context is required.");
  if (typeof gl.texStorage2D !== "function") throw new Error("WebGL2 is required.");
  const tracker = new ResourceTracker(gl);

  const meshProgram = createProgram(gl, tracker, MESH_VERTEX_SHADER, MESH_FRAGMENT_SHADER, "mesh");
  const clipProgram = createProgram(gl, tracker, CLIP_VERTEX_SHADER, CLIP_FRAGMENT_SHADER, "clip");
  const meshProjection = gl.getUniformLocation(meshProgram, "u_projection");
  const meshTexture = gl.getUniformLocation(meshProgram, "u_texture");
  const meshPma = gl.getUniformLocation(meshProgram, "u_pma");
  const clipProjection = gl.getUniformLocation(clipProgram, "u_projection");

  const drawVertexBuffer = gl.createBuffer();
  tracker.track("buffer", drawVertexBuffer);
  const drawIndexBuffer = gl.createBuffer();
  tracker.track("buffer", drawIndexBuffer);
  const drawVao = gl.createVertexArray();
  tracker.track("vertexArray", drawVao);
  gl.bindVertexArray(drawVao);
  gl.bindBuffer(gl.ARRAY_BUFFER, drawVertexBuffer);
  configureAttribute(gl, meshProgram, "a_position", 2, 0);
  configureAttribute(gl, meshProgram, "a_uv", 2, 8);
  configureAttribute(gl, meshProgram, "a_color", 4, 16);
  configureAttribute(gl, meshProgram, "a_dark", 4, 32);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, drawIndexBuffer);
  gl.bindVertexArray(null);

  const clipVertexBuffer = gl.createBuffer();
  tracker.track("buffer", clipVertexBuffer);
  const clipVao = gl.createVertexArray();
  tracker.track("vertexArray", clipVao);
  gl.bindVertexArray(clipVao);
  gl.bindBuffer(gl.ARRAY_BUFFER, clipVertexBuffer);
  const clipPosition = gl.getAttribLocation(clipProgram, "a_position");
  gl.enableVertexAttribArray(clipPosition);
  gl.vertexAttribPointer(clipPosition, 2, gl.FLOAT, false, 0, 0);
  gl.bindVertexArray(null);

  const pages = new Map();
  const diagnostics = [];

  function pageSettings(name) {
    const page = atlas?.pages?.find((candidate) => candidate.name === name) ?? null;
    return {
      pma: page?.pma ?? false,
      filterMin: page?.filterMin ?? "linear",
      filterMag: page?.filterMag ?? "linear",
    };
  }

  function uploadPage(name, image, overrides = {}) {
    if (pages.has(name)) {
      diagnostics.push({ severity: "warning", code: RENDER_CODES.TEXTURE_PAGE_DUPLICATE, message: `Page "${name}" was uploaded twice; the last upload wins.`, page: name });
      tracker.release(pages.get(name).resourceId);
      pages.delete(name);
    }
    const settings = { ...pageSettings(name), ...overrides };
    const created = createPageTexture(gl, tracker, { image, ...settings });
    const record = { ...created, name, width: image?.width ?? 0, height: image?.height ?? 0 };
    pages.set(name, record);
    return record;
  }

  if (images) {
    for (const [name, image] of images instanceof Map ? images.entries() : Object.entries(images)) uploadPage(name, image);
  }

  const stats = { frames: 0, drawCalls: 0, clipDraws: 0, missingPages: 0 };

  function render(frame, { clearColor = [0, 0, 0, 0], width = null, height = null } = {}) {
    const viewWidth = width ?? frame.width;
    const viewHeight = height ?? frame.height;
    gl.viewport(0, 0, viewWidth, viewHeight);
    gl.disable(gl.DEPTH_TEST);
    gl.depthMask(false);
    gl.disable(gl.CULL_FACE);
    gl.disable(gl.SCISSOR_TEST);
    gl.enable(gl.STENCIL_TEST);
    gl.stencilMask(0xff);
    gl.clearColor(clearColor[0], clearColor[1], clearColor[2], clearColor[3]);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.STENCIL_BUFFER_BIT);

    const projection = projectionUniform(frame.camera);

    gl.bindBuffer(gl.ARRAY_BUFFER, drawVertexBuffer);
    gl.bufferData(gl.ARRAY_BUFFER, frame.batches.vertices, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, drawIndexBuffer);
    gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, frame.batches.indices, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, clipVertexBuffer);
    gl.bufferData(gl.ARRAY_BUFFER, frame.batches.clipVertices, gl.DYNAMIC_DRAW);
    gl.bindBuffer(gl.ARRAY_BUFFER, null);

    gl.useProgram(meshProgram);
    gl.uniform4fv(meshProjection, projection);
    gl.uniform1i(meshTexture, 0);
    gl.activeTexture(gl.TEXTURE0);

    gl.frontFace(gl.CCW); // clip polygons are normalized to CCW in world space and NDC keeps Y up
    let drawCalls = 0;
    let clipDraws = 0;
    let missingPages = 0;
    for (const command of frame.batches.commands) {
      if (command.kind === "clip" || command.kind === "unclip") {
        const geometry = frame.batches.clipGeometry[command.clipIndex];
        gl.useProgram(clipProgram);
        gl.uniform4fv(clipProjection, projection);
        gl.bindVertexArray(clipVao);
        gl.colorMask(false, false, false, false);
        gl.stencilMask(0xff);
        gl.enable(gl.STENCIL_TEST);
        gl.stencilFunc(gl.ALWAYS, 0, 0xff);
        if (command.reverse) {
          gl.stencilOpSeparate(gl.FRONT, gl.KEEP, gl.KEEP, gl.DECR_WRAP);
          gl.stencilOpSeparate(gl.BACK, gl.KEEP, gl.KEEP, gl.INCR_WRAP);
        } else {
          gl.stencilOpSeparate(gl.FRONT, gl.KEEP, gl.KEEP, gl.INCR_WRAP);
          gl.stencilOpSeparate(gl.BACK, gl.KEEP, gl.KEEP, gl.DECR_WRAP);
        }
        gl.drawArrays(gl.TRIANGLE_FAN, geometry.start, geometry.count);
        clipDraws += 1;
        continue;
      }
      const page = pages.get(command.pageName);
      if (!page) { missingPages += 1; continue; }
      gl.useProgram(meshProgram);
      gl.bindVertexArray(drawVao);
      gl.colorMask(true, true, true, true);
      const blend = blendStateFor(command.blend);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl[blend.src], gl[blend.dst]);
      if (command.clipDepth > 0) {
        gl.enable(gl.STENCIL_TEST);
        gl.stencilMask(0x00);
        gl.stencilFunc(gl.EQUAL, command.clipDepth, 0xff);
        gl.stencilOp(gl.KEEP, gl.KEEP, gl.KEEP);
      } else {
        gl.disable(gl.STENCIL_TEST);
      }
      gl.bindTexture(gl.TEXTURE_2D, page.texture);
      gl.uniform1i(meshPma, page.pma ? 1 : 0);
      gl.drawElements(gl.TRIANGLES, command.count, gl.UNSIGNED_INT, command.start * 4);
      drawCalls += 1;
    }

    gl.disable(gl.BLEND);
    gl.disable(gl.STENCIL_TEST);
    gl.colorMask(true, true, true, true);
    gl.stencilMask(0xff);
    gl.bindVertexArray(null);
    stats.frames += 1;
    stats.drawCalls += drawCalls;
    stats.clipDraws += clipDraws;
    stats.missingPages += missingPages;
    return { drawCalls, clipDraws, missingPages };
  }

  function readPixels({ x = 0, y = 0, width = gl.drawingBufferWidth, height = gl.drawingBufferHeight, flipY = true } = {}) {
    const data = new Uint8Array(width * height * 4);
    gl.readPixels(x, y, width, height, gl.RGBA, gl.UNSIGNED_BYTE, data);
    if (!flipY) return { width, height, data };
    const flipped = new Uint8Array(data.length);
    const rowBytes = width * 4;
    for (let row = 0; row < height; row += 1) {
      flipped.set(data.subarray(row * rowBytes, (row + 1) * rowBytes), (height - 1 - row) * rowBytes);
    }
    return { width, height, data: flipped };
  }

  return {
    gl,
    pages,
    diagnostics,
    render,
    readPixels,
    uploadPage,
    stats: () => ({ ...stats, resources: tracker.stats() }),
    resourceStats: () => tracker.stats(),
    dispose() {
      tracker.disposeAll();
      pages.clear();
    },
  };
}