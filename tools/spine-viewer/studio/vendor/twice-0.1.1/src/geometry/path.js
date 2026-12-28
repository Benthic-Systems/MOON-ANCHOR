import { pushError, pushWarning } from "./common.js";
import { computeVertexPositions } from "./vertices.js";

export function cubicPoint(p0, p1, p2, p3, t) {
  const u = 1 - t;
  return {
    x: u * u * u * p0.x + 3 * u * u * t * p1.x + 3 * u * t * t * p2.x + t * t * t * p3.x,
    y: u * u * u * p0.y + 3 * u * u * t * p1.y + 3 * u * t * t * p2.y + t * t * t * p3.y,
  };
}

export function cubicDerivative(p0, p1, p2, p3, t) {
  const u = 1 - t;
  return {
    x: 3 * u * u * (p1.x - p0.x) + 6 * u * t * (p2.x - p1.x) + 3 * t * t * (p3.x - p2.x),
    y: 3 * u * u * (p1.y - p0.y) + 6 * u * t * (p2.y - p1.y) + 3 * t * t * (p3.y - p2.y),
  };
}

/**
 * Build cubic segments from native control points. Closed paths reuse the
 * first point as the final control point of the last segment, which explains
 * the native 24-vertices/8-lengths layout.
 */
export function buildPathSegments(points, closed = false) {
  const diagnostics = [];
  if (!Array.isArray(points) || points.length < 4) {
    pushError(diagnostics, "GEOMETRY_PATH_TOO_SHORT", "A path needs at least four control points.", { pointCount: points?.length ?? 0 });
    return { segments: [], diagnostics };
  }
  const segments = [];
  if (closed) {
    const count = Math.floor(points.length / 3);
    for (let index = 0; index < count; index += 1) {
      segments.push({
        index,
        p0: points[index * 3],
        p1: points[index * 3 + 1],
        p2: points[index * 3 + 2],
        p3: points[(index * 3 + 3) % points.length],
      });
    }
  } else {
    const count = Math.floor((points.length - 1) / 3);
    for (let index = 0; index < count; index += 1) {
      segments.push({
        index,
        p0: points[index * 3],
        p1: points[index * 3 + 1],
        p2: points[index * 3 + 2],
        p3: points[index * 3 + 3],
      });
    }
    const used = 1 + count * 3;
    if (used < points.length) pushWarning(diagnostics, "GEOMETRY_PATH_TRAILING_POINTS", "Trailing control points do not form a complete segment.", { unused: points.length - used });
  }
  if (segments.length === 0) pushError(diagnostics, "GEOMETRY_PATH_DEGENERATE", "No complete path segments.");
  return { segments, diagnostics };
}

function midpoint(a, b) {
  return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
}

/** Adaptive de Casteljau flattening with parameter values. */
export function flattenSegment(segment, tolerance = 0.01) {
  const out = [{ t: 0, x: segment.p0.x, y: segment.p0.y }];
  const recurse = (p0, p1, p2, p3, t0, t1, depth) => {
    const chord = Math.hypot(p3.x - p0.x, p3.y - p0.y);
    const control = Math.hypot(p1.x - p0.x, p1.y - p0.y)
      + Math.hypot(p2.x - p1.x, p2.y - p1.y)
      + Math.hypot(p3.x - p2.x, p3.y - p2.y);
    if (control - chord <= tolerance || depth >= 24) {
      out.push({ t: t1, x: p3.x, y: p3.y });
      return;
    }
    const p01 = midpoint(p0, p1);
    const p12 = midpoint(p1, p2);
    const p23 = midpoint(p2, p3);
    const p012 = midpoint(p01, p12);
    const p123 = midpoint(p12, p23);
    const p0123 = midpoint(p012, p123);
    const tm = (t0 + t1) / 2;
    recurse(p0, p01, p012, p0123, t0, tm, depth + 1);
    recurse(p0123, p123, p23, p3, tm, t1, depth + 1);
  };
  recurse(segment.p0, segment.p1, segment.p2, segment.p3, 0, 1, 0);
  return out;
}

export function measurePath(segments, tolerance = 0.01) {
  const diagnostics = [];
  const measured = [];
  let cumulative = 0;
  for (const segment of segments) {
    const points = flattenSegment(segment, tolerance);
    const lengths = [0];
    let length = 0;
    for (let index = 1; index < points.length; index += 1) {
      length += Math.hypot(points[index].x - points[index - 1].x, points[index].y - points[index - 1].y);
      lengths.push(length);
    }
    if (length <= 1e-9) pushWarning(diagnostics, "GEOMETRY_PATH_SEGMENT_DEGENERATE", "Path segment has zero length.", { segment: segment.index });
    measured.push({ segment, points, lengths, length, start: cumulative });
    cumulative += length;
  }
  return { segments: measured, totalLength: cumulative, diagnostics };
}

export function tangentAt(segment, t) {
  const derivative = cubicDerivative(segment.p0, segment.p1, segment.p2, segment.p3, t);
  const length = Math.hypot(derivative.x, derivative.y);
  if (length > 1e-9) return { x: derivative.x / length, y: derivative.y / length, angle: Math.atan2(derivative.y, derivative.x), degenerate: false };
  const chord = { x: segment.p3.x - segment.p0.x, y: segment.p3.y - segment.p0.y };
  const chordLength = Math.hypot(chord.x, chord.y);
  if (chordLength > 1e-9) return { x: chord.x / chordLength, y: chord.y / chordLength, angle: Math.atan2(chord.y, chord.x), degenerate: true };
  return { x: 1, y: 0, angle: 0, degenerate: true };
}

function pointAtT(measuredSegment, t) {
  const points = measuredSegment.points;
  if (t <= 0) return { x: points[0].x, y: points[0].y, distance: 0 };
  if (t >= 1) return { x: points[points.length - 1].x, y: points[points.length - 1].y, distance: measuredSegment.length };
  for (let index = 1; index < points.length; index += 1) {
    if (points[index].t >= t) {
      const previous = points[index - 1];
      const current = points[index];
      const span = current.t - previous.t;
      const alpha = span <= 0 ? 0 : (t - previous.t) / span;
      return {
        x: previous.x + (current.x - previous.x) * alpha,
        y: previous.y + (current.y - previous.y) * alpha,
        distance: previous.t === 0 && index === 1 ? measuredSegment.lengths[0] : measuredSegment.lengths[index - 1] + (measuredSegment.lengths[index] - measuredSegment.lengths[index - 1]) * alpha,
      };
    }
  }
  const last = points[points.length - 1];
  return { x: last.x, y: last.y, distance: measuredSegment.length };
}

function tAtDistance(measuredSegment, distance) {
  const target = Math.max(0, Math.min(measuredSegment.length, distance));
  const lengths = measuredSegment.lengths;
  for (let index = 1; index < lengths.length; index += 1) {
    if (lengths[index] >= target) {
      const span = lengths[index] - lengths[index - 1];
      const alpha = span <= 0 ? 0 : (target - lengths[index - 1]) / span;
      return measuredSegment.points[index - 1].t + (measuredSegment.points[index].t - measuredSegment.points[index - 1].t) * alpha;
    }
  }
  return 1;
}

export function compareNativeLengths(measured, nativeLengths, threshold = 0.01) {
  const diagnostics = [];
  if (!Array.isArray(nativeLengths)) return { ok: true, diagnostics, maxRelativeError: null };
  if (nativeLengths.length !== measured.segments.length) {
    pushWarning(diagnostics, "GEOMETRY_PATH_NATIVE_LENGTH_COUNT", "Native path length count does not match computed segments.", { native: nativeLengths.length, computed: measured.segments.length });
    return { ok: false, diagnostics, maxRelativeError: null };
  }
  // Native 3.8 lengths are cumulative from the path start to each curve end.
  let cumulative = 0;
  const cumulativeLengths = measured.segments.map((segment) => {
    cumulative += segment.length;
    return cumulative;
  });
  let maxRelativeError = 0;
  measured.segments.forEach((segment, index) => {
    const native = nativeLengths[index];
    if (!Number.isFinite(native) || native <= 0) return;
    const relative = Math.abs(cumulativeLengths[index] - native) / native;
    if (relative > maxRelativeError) maxRelativeError = relative;
  });
  for (let index = 1; index < nativeLengths.length; index += 1) {
    if (nativeLengths[index] < nativeLengths[index - 1]) {
      pushWarning(diagnostics, "GEOMETRY_PATH_NATIVE_LENGTH_NOT_MONOTONIC", "Native cumulative path lengths are not monotonic.", { index });
      break;
    }
  }
  if (maxRelativeError > threshold) pushWarning(diagnostics, "GEOMETRY_PATH_NATIVE_LENGTH_MISMATCH", "Computed cumulative path lengths differ from native lengths.", { maxRelativeError, threshold });
  return { ok: maxRelativeError <= threshold, diagnostics, maxRelativeError };
}

export function createPathGeometry({ attachment, worldTransforms, slotBoneIndex, tolerance = 0.01 }) {
  const diagnostics = [];
  if (!attachment || attachment.type !== "path") {
    pushError(diagnostics, "GEOMETRY_PATH_ATTACHMENT_INVALID", "Attachment is not a path.");
    return { segments: [], measured: null, totalLength: 0, closed: false, nativeLengths: [], comparison: null, diagnostics };
  }
  const vertexResult = computeVertexPositions({
    vertices: attachment.vertices,
    weighted: attachment.weighted,
    worldTransforms,
    slotBoneIndex,
    deformOffsets: [],
  });
  diagnostics.push(...vertexResult.diagnostics);
  const points = [];
  for (let index = 0; index < vertexResult.positions.length; index += 2) points.push({ x: vertexResult.positions[index], y: vertexResult.positions[index + 1] });
  const built = buildPathSegments(points, attachment.closed);
  diagnostics.push(...built.diagnostics);
  const measured = measurePath(built.segments, tolerance);
  diagnostics.push(...measured.diagnostics);
  const nativeLengths = Array.isArray(attachment.lengths) ? attachment.lengths : [];
  const comparison = compareNativeLengths(measured, nativeLengths);
  diagnostics.push(...comparison.diagnostics);
  return { points, segments: built.segments, measured, totalLength: measured.totalLength, closed: attachment.closed, nativeLengths, comparison, diagnostics };
}

/**
 * Evaluate a path. constantSpeed=true maps percent to arc length;
 * constantSpeed=false maps percent uniformly across segment parameters.
 * lengthSource="native" uses native segment lengths for segment selection.
 */
export function evaluatePath(geometry, percent, { constantSpeed = true, lengthSource = "measured" } = {}) {
  const diagnostics = [];
  const measured = geometry?.measured;
  if (!measured || measured.segments.length === 0) {
    pushError(diagnostics, "GEOMETRY_PATH_EMPTY", "Path has no measured segments.");
    return { x: 0, y: 0, t: 0, segmentIndex: -1, tangent: null, distance: 0, percent, diagnostics };
  }
  let p = percent;
  if (geometry.closed) p = ((p % 1) + 1) % 1;
  else p = Math.max(0, Math.min(1, p));

  if (!constantSpeed) {
    let index;
    let t;
    if (lengthSource === "native" && geometry.nativeLengths.length === measured.segments.length) {
      const deltas = geometry.nativeLengths.map((value, i) => Math.max(0, i === 0 ? value : value - geometry.nativeLengths[i - 1]));
      const nativeTotal = deltas.reduce((sum, value) => sum + value, 0);
      if (nativeTotal > 0) {
        const target = p * nativeTotal;
        let walked = 0;
        index = deltas.length - 1;
        t = 1;
        for (let i = 0; i < deltas.length; i += 1) {
          if (walked + deltas[i] >= target) {
            index = i;
            t = deltas[i] > 0 ? (target - walked) / deltas[i] : 0;
            break;
          }
          walked += deltas[i];
        }
      }
    }
    if (index === undefined) {
      const scaled = p * measured.segments.length;
      index = Math.min(measured.segments.length - 1, Math.floor(scaled));
      t = scaled - index;
    }
    const segment = measured.segments[index];
    const point = pointAtT(segment, t);
    return { ...point, t, segmentIndex: index, tangent: tangentAt(segment.segment, t), percent: p, diagnostics };
  }

  const lengths = lengthSource === "native" && geometry.nativeLengths.length === measured.segments.length
    ? geometry.nativeLengths.map((value, index) => Math.max(0, index === 0 ? value : value - geometry.nativeLengths[index - 1]))
    : measured.segments.map((segment) => segment.length);
  const total = lengths.reduce((sum, value) => sum + Math.max(0, value), 0);
  if (total <= 0) {
    pushWarning(diagnostics, "GEOMETRY_PATH_DEGENERATE", "Path has zero total length.");
    return { x: measured.segments[0].points[0].x, y: measured.segments[0].points[0].y, t: 0, segmentIndex: 0, tangent: tangentAt(measured.segments[0].segment, 0), distance: 0, percent: p, diagnostics };
  }
  const target = p * total;
  let walked = 0;
  let index = measured.segments.length - 1;
  let local = lengths[index];
  for (let i = 0; i < lengths.length; i += 1) {
    const length = Math.max(0, lengths[i]);
    if (walked + length >= target) {
      index = i;
      local = target - walked;
      break;
    }
    walked += length;
  }
  const segment = measured.segments[index];
  const localLength = lengthSource === "native" && segment.length > 0
    ? (local / Math.max(lengths[index], 1e-12)) * segment.length
    : local;
  const t = tAtDistance(segment, localLength);
  const point = pointAtT(segment, t);
  return { ...point, t, segmentIndex: index, tangent: tangentAt(segment.segment, t), percent: p, diagnostics };
}