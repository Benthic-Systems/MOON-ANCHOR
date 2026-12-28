/**
 * Tracks every GPU object created by the renderer so disposal is complete and
 * leaks are observable. Counts are per kind and reported by stats().
 */
export class ResourceTracker {
  constructor(gl) {
    this.gl = gl;
    this.nextId = 1;
    this.records = new Map();
  }

  track(kind, object) {
    const id = this.nextId;
    this.nextId += 1;
    this.records.set(id, { id, kind, object, alive: true });
    return id;
  }

  release(id) {
    const record = this.records.get(id);
    if (!record || !record.alive) return false;
    this.deleteRecord(record);
    return true;
  }

  deleteRecord(record) {
    const gl = this.gl;
    switch (record.kind) {
      case "texture": gl.deleteTexture(record.object); break;
      case "buffer": gl.deleteBuffer(record.object); break;
      case "program": gl.deleteProgram(record.object); break;
      case "shader": gl.deleteShader(record.object); break;
      case "vertexArray": gl.deleteVertexArray(record.object); break;
      case "framebuffer": gl.deleteFramebuffer(record.object); break;
      default: throw new Error(`Unknown GPU resource kind: ${record.kind}`);
    }
    record.alive = false;
  }

  disposeAll() {
    for (const record of this.records.values()) {
      if (record.alive) this.deleteRecord(record);
    }
  }

  stats() {
    const counts = {};
    let total = 0;
    for (const record of this.records.values()) {
      if (!record.alive) continue;
      counts[record.kind] = (counts[record.kind] || 0) + 1;
      total += 1;
    }
    return { ...counts, total };
  }

  liveObjects(kind = null) {
    return [...this.records.values()].filter((record) => record.alive && (kind === null || record.kind === kind)).map((record) => record.object);
  }
}