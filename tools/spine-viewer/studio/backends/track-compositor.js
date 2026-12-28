import {
  applyAnimationToPose,
  applyConstraints,
  computeWorldTransforms,
  createPose,
  resolveConstraintParameters,
  sampleDiscrete,
  sampleTimeline,
} from "@benthic-systems/twice";

const BONE_PROPERTIES = {
  rotate: ["rotation"],
  translate: ["x", "y"],
  scale: ["scaleX", "scaleY"],
  shear: ["shearX", "shearY"],
};

const WHITE = { r: 1, g: 1, b: 1, a: 1 };
const clamp01 = (value) => Math.min(1, Math.max(0, value));

function mixNumber(a, b, t) { return a + (b - a) * t; }
function mixColor(a, b, t) {
  return { r: mixNumber(a.r, b.r, t), g: mixNumber(a.g, b.g, t), b: mixNumber(a.b, b.b, t), a: mixNumber(a.a, b.a, t) };
}
function mixArray(a, b, t) {
  const length = Math.max(a.length, b.length);
  const out = new Array(length);
  for (let index = 0; index < length; index += 1) out[index] = mixNumber(a[index] ?? 0, b[index] ?? 0, t);
  return out;
}

function timeline(type, target, targetIndex, frames) {
  return {
    type, target, targetIndex, duration: 0, defaults: {},
    frames: frames.map((frame) => ({ curve: { type: "linear" }, ...frame })),
  };
}

/** Bone properties animated by an animation, keyed by bone name. */
export function animatedProperties(animation) {
  const map = new Map();
  if (!animation) return map;
  for (const [boneName, kinds] of Object.entries(animation.bones || {})) {
    const set = new Set();
    for (const kind of Object.keys(kinds)) for (const property of BONE_PROPERTIES[kind] || []) set.add(property);
    if (set.size) map.set(boneName, set);
  }
  return map;
}

/**
 * Deterministic multi-track compositor.
 *
 * Semantics (an explicit approximation, not Spine AnimationState parity):
 * - tracks are applied in ascending index order; higher tracks override lower;
 * - bone properties are blended by track weight, with a mix cross-fade between
 *   the outgoing and incoming animation on the same track;
 * - slot colors are blended by weight from white; discrete data (attachments,
 *   deform, draw order, constraint mixes) comes from the highest track with
 *   weight >= 0.5;
 * - every baked timeline is sampled at its own track's time and emitted as a
 *   constant frame at time 0, so a single buildRenderFrame call stays correct.
 */
export function createTrackCompositor({ skeleton, maxTracks = 32 } = {}) {
  if (!skeleton) throw new TypeError("track compositor requires a parsed skeleton");
  const tracks = new Map();
  let timeScale = 1;

  function progressOf(track) {
    if (!track.mix) return 1;
    if (!(track.mix.duration > 0)) return 1;
    return clamp01(track.mix.elapsed / track.mix.duration);
  }

  function weightOf(track) {
    if (!track.mix) return 1;
    const progress = progressOf(track);
    if (track.mix.toEmpty) return 1 - progress;
    if (track.mix.fromAnimation) return 1;
    return progress;
  }

  function crossfadeOf(track) {
    // Fading to empty must attenuate the live outgoing pose; cross-fading it
    // against a frozen snapshot would freeze/slow the animation during the fade.
    if (track.mix && track.mix.toEmpty) return 1;
    return track.mix && track.mix.fromAnimation ? progressOf(track) : 1;
  }

  function evaluate(animation, time) {
    const pose = createPose(skeleton);
    if (animation) applyAnimationToPose(pose, animation, time);
    return pose;
  }

  function orderedTracks() {
    return [...tracks.values()].sort((a, b) => a.index - b.index);
  }

  function highestTrack(predicate) {
    const ordered = orderedTracks();
    for (let index = ordered.length - 1; index >= 0; index -= 1) {
      const track = ordered[index];
      if (weightOf(track) < 0.5) continue;
      const found = predicate(track);
      if (found) return track;
    }
    return null;
  }

  function bakeSlots(active, baked) {
    const colors = new Map();
    for (const track of active) {
      const weight = weightOf(track);
      if (weight <= 0) continue;
      for (const [slotName, kinds] of Object.entries(track.animation.slots || {})) {
        const slotIndex = skeleton.slotIndexByName.get(slotName);
        const target = baked.slots[slotName] ||= {};
        if (kinds.color) {
          const sampled = sampleTimeline(kinds.color.frames, track.time, (values) => values.color, mixColor);
          if (sampled !== null) colors.set(slotName, mixColor(colors.get(slotName) ?? WHITE, sampled, weight));
        }
        if (kinds.attachment && weight >= 0.5) {
          const name = sampleDiscrete(kinds.attachment.frames, track.time, (values) => values.name);
          if (name !== undefined) target.attachment = timeline("attachment", slotName, slotIndex, [{ time: 0, values: { name } }]);
        }
      }
    }
    for (const [slotName, color] of colors) {
      const slotIndex = skeleton.slotIndexByName.get(slotName);
      baked.slots[slotName] ||= {};
      baked.slots[slotName].color = timeline("color", slotName, slotIndex, [{ time: 0, values: { color } }]);
    }
  }

  function bakeDeform(active, baked) {
    for (const track of active) {
      if (weightOf(track) < 0.5) continue;
      for (const [skinName, slotMap] of Object.entries(track.animation.deform || {})) {
        for (const [slotName, attachmentMap] of Object.entries(slotMap)) {
          for (const [attachmentName, source] of Object.entries(attachmentMap)) {
            const offsets = sampleTimeline(source.frames, track.time, (values) => values.offsets, mixArray);
            if (offsets === null) continue;
            baked.deform[skinName] ||= {};
            baked.deform[skinName][slotName] ||= {};
            baked.deform[skinName][slotName][attachmentName] = timeline("deform", attachmentName, null, [{ time: 0, values: { offsets } }]);
          }
        }
      }
    }
  }

  function bakeDrawOrder(active, baked) {
    const track = highestTrack((candidate) => candidate.animation.drawOrder);
    if (!track) return;
    const offsets = sampleDiscrete(track.animation.drawOrder.frames, track.time, (values) => values.offsets);
    if (offsets !== undefined) baked.drawOrder = timeline("drawOrder", null, null, [{ time: 0, values: { offsets } }]);
  }

  function bakeConstraints(active, baked) {
    for (const constraint of skeleton.constraints.ordered || []) {
      const track = highestTrack((candidate) => {
        if (constraint.type === "transform") return candidate.animation.transform?.[constraint.name];
        if (constraint.type === "ik") return candidate.animation.ik?.[constraint.name];
        if (constraint.type === "path") return candidate.animation.path?.[constraint.name];
        return null;
      });
      if (!track) continue;
      const params = resolveConstraintParameters(constraint, track.animation, track.time);
      if (constraint.type === "transform") {
        baked.transform[constraint.name] = timeline("transform", constraint.name, null, [{ time: 0, values: { ...params } }]);
      } else if (constraint.type === "ik") {
        if (params.mix !== undefined) baked.ik[constraint.name] = timeline("ik", constraint.name, null, [{ time: 0, values: { mix: params.mix, bendPositive: params.bendPositive } }]);
      } else if (constraint.type === "path") {
        const groups = {};
        const frame = (values) => ({ frames: [{ time: 0, curve: { type: "linear" }, values }] });
        if (params.position !== undefined) groups.position = frame({ position: params.position });
        if (params.spacing !== undefined) groups.spacing = frame({ spacing: params.spacing });
        if (params.rotateMix !== undefined || params.translateMix !== undefined) groups.mix = frame({ rotateMix: params.rotateMix, translateMix: params.translateMix });
        if (Object.keys(groups).length) baked.path[constraint.name] = groups;
      }
    }
  }

  function bakeAnimation(active) {
    const baked = { bones: {}, slots: {}, deform: {}, drawOrder: null, events: {}, path: {}, ik: {}, transform: {}, duration: 0 };
    bakeSlots(active, baked);
    bakeDeform(active, baked);
    bakeDrawOrder(active, baked);
    bakeConstraints(active, baked);
    return baked;
  }

  function apply({ activeSkinName = "default" } = {}) {
    const active = orderedTracks();
    const composite = createPose(skeleton);
    for (const track of active) {
      const weight = weightOf(track);
      if (weight <= 0) continue;
      const toPose = evaluate(track.animation, track.time);
      const fromPose = track.mix && track.mix.fromAnimation ? evaluate(track.mix.fromAnimation, track.mix.fromTime) : null;
      const properties = animatedProperties(track.animation);
      if (fromPose) {
        for (const [boneName, set] of animatedProperties(track.mix.fromAnimation)) {
          if (!properties.has(boneName)) properties.set(boneName, new Set());
          for (const property of set) properties.get(boneName).add(property);
        }
      }
      const crossfade = crossfadeOf(track);
      for (const [boneName, set] of properties) {
        const boneIndex = skeleton.boneIndexByName.get(boneName);
        if (boneIndex === undefined) continue;
        for (const property of set) {
          const fallback = property.startsWith("scale") ? 1 : 0;
          const to = toPose.bones[boneIndex][property] ?? fallback;
          const from = fromPose ? (fromPose.bones[boneIndex][property] ?? fallback) : composite.bones[boneIndex][property];
          const blended = from + (to - from) * crossfade;
          composite.bones[boneIndex][property] += (blended - composite.bones[boneIndex][property]) * weight;
        }
      }
    }
    const animation = bakeAnimation(active);
    composite.world = computeWorldTransforms(composite);
    applyConstraints(composite, skeleton.constraints, { animation, time: 0, activeSkinName });
    return {
      pose: composite,
      animation,
      tracks: active.map((track) => ({
        index: track.index, name: track.name, time: track.time,
        duration: track.duration, loop: track.loop, weight: weightOf(track),
      })),
    };
  }

  function update(dt) {
    const step = (Number(dt) || 0) * timeScale;
    for (const [index, track] of [...tracks]) {
      track.time += step;
      if (track.duration > 0) {
        if (track.loop) track.time = ((track.time % track.duration) + track.duration) % track.duration;
        else track.time = Math.min(track.duration, Math.max(0, track.time));
      } else {
        track.time = Math.max(0, track.time);
      }
      if (track.mix) {
        track.mix.elapsed += Math.abs(step);
        if (track.mix.elapsed >= track.mix.duration) {
          if (track.mix.toEmpty) { tracks.delete(index); continue; }
          track.mix = null;
        }
      }
    }
  }

  function entry(index) {
    const track = tracks.get(index);
    if (!track) return null;
    return {
      name: track.name, time: track.time, duration: track.duration,
      loop: track.loop, mixDuration: track.mix ? track.mix.duration : 0,
      weight: weightOf(track),
    };
  }

  return {
    maxTracks,
    setTrack(index, name, options = {}) {
      if (!Number.isInteger(index) || index < 0 || index >= maxTracks) return false;
      if (name === null || name === undefined) return false;
      const animation = skeleton.animationByName.get(name);
      if (!animation) return false;
      const existing = tracks.get(index);
      if (existing && existing.name === name) {
        // Same animation: update loop in place. A mix is a no-op here because
        // there is nothing to cross-fade; retrigger requires clearTrack first.
        if (options.loop !== undefined) existing.loop = options.loop !== false;
        return true;
      }
      const mix = Number(options.mix) || 0;
      const next = {
        index, name, animation, duration: animation.duration,
        time: 0, loop: options.loop !== false, mix: null,
      };
      if (mix > 0) {
        if (existing) next.mix = { fromAnimation: existing.animation, fromTime: existing.time, elapsed: 0, duration: mix, toEmpty: false };
        else next.mix = { fromAnimation: null, fromTime: 0, elapsed: 0, duration: mix, toEmpty: false };
      }
      tracks.set(index, next);
      return true;
    },
    clearTrack(index) { return tracks.delete(index); },
    setEmpty(index, mixDuration = 0) {
      const track = tracks.get(index);
      if (!track) return false;
      const mix = Number(mixDuration) || 0;
      if (mix > 0) track.mix = { fromAnimation: track.animation, fromTime: track.time, elapsed: 0, duration: mix, toEmpty: true };
      else tracks.delete(index);
      return true;
    },
    clearTracks() { tracks.clear(); },
    setTimeScale(value) {
      const next = Number(value);
      timeScale = Number.isFinite(next) ? next : 1;
      return timeScale;
    },
    get timeScale() { return timeScale; },
    update,
    apply,
    entry,
    setTrackTime(index, seconds) {
      const track = tracks.get(index);
      if (!track) return false;
      track.mix = null;
      const value = Math.max(0, Number(seconds) || 0);
      track.time = track.loop && track.duration > 0 ? value % track.duration : Math.min(track.duration, value);
      return track.time;
    },
    tracks: () => orderedTracks().map((track) => ({
      index: track.index, name: track.name, time: track.time,
      duration: track.duration, loop: track.loop, weight: weightOf(track),
    })),
    trackCount: () => tracks.size,
  };
}
