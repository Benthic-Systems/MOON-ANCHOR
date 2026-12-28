import { sampleKeyframedValue } from "../math/interpolation.js";
import { applyIkConstraint } from "./ik.js";
import { applyPathConstraint } from "./path.js";
import { report } from "./pose.js";
import { applyTransformConstraint } from "./transform.js";

function curveOf(frame) {
  if (frame.curve.type === "stepped") return "stepped";
  if (frame.curve.type === "bezier") return frame.curve.points;
  return undefined;
}

function sampleFrameProperty(frames, time, key, fallback) {
  if (!Array.isArray(frames) || frames.length === 0) return fallback;
  const mapped = frames.map((frame) => ({
    time: frame.time,
    value: frame.values[key] ?? fallback,
    curve: curveOf(frame),
  }));
  return sampleKeyframedValue(mapped, time);
}

function sampleBendPositive(frames, time, fallback) {
  if (!Array.isArray(frames) || frames.length === 0) return fallback;
  let value = fallback;
  for (const frame of frames) {
    if (frame.time <= time) value = frame.values.bendPositive;
  }
  return value;
}

/** Merge animated constraint parameters at a time. */
export function resolveConstraintParameters(constraint, animation, time) {
  const params = {};
  if (!animation) return params;
  if (constraint.type === "transform") {
    const frames = animation.transform?.[constraint.name]?.frames;
    if (frames) for (const key of ["rotateMix", "translateMix", "scaleMix", "shearMix"]) params[key] = sampleFrameProperty(frames, time, key, constraint[key]);
  } else if (constraint.type === "ik") {
    const frames = animation.ik?.[constraint.name]?.frames;
    if (frames) {
      params.mix = sampleFrameProperty(frames, time, "mix", constraint.mix);
      params.bendPositive = sampleBendPositive(frames, time, constraint.bendPositive);
    }
  } else if (constraint.type === "path") {
    const groups = animation.path?.[constraint.name];
    if (groups) {
      if (groups.position) params.position = sampleFrameProperty(groups.position.frames, time, "position", constraint.position);
      if (groups.spacing) params.spacing = sampleFrameProperty(groups.spacing.frames, time, "spacing", constraint.spacing);
      if (groups.mix) {
        params.rotateMix = sampleFrameProperty(groups.mix.frames, time, "rotateMix", constraint.rotateMix);
        params.translateMix = sampleFrameProperty(groups.mix.frames, time, "translateMix", constraint.translateMix);
      }
    }
  }
  return params;
}

/** Evaluate all constraints in global order against a mutable pose. */
export function applyConstraints(pose, constraints, options = {}) {
  const ordered = constraints?.ordered ?? [];
  for (const constraint of ordered) {
    const params = resolveConstraintParameters(constraint, options.animation, options.time ?? 0);
    if (constraint.type === "transform") applyTransformConstraint(pose, constraint, params);
    else if (constraint.type === "ik") applyIkConstraint(pose, constraint, params);
    else if (constraint.type === "path") applyPathConstraint(pose, constraint, params, options);
    else if (constraint.type === "physics") report(pose, "warning", "CONSTRAINT_PHYSICS_UNSUPPORTED", `Physics constraint "${constraint.name}" is not supported.`);
  }
  return pose;
}