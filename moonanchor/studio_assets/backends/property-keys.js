/**
 * Property identifiers for the layer-conflict inspector.
 *
 * The private Studio wraps the official runtime's getPropertyIds() with the
 * timeline's bone/slot index:  b<boneIndex>:<id>, s<slotIndex>:<id>, g:<id>.
 * The runtime ids are numeric PropertyId values with a target index suffix,
 * e.g. b1:1|1 (translate X on bone 1) or g:16|0 (transform constraint 0).
 * This module reproduces that shape from TWICE's parsed model.
 *
 * Declared difference: the official runtime uses numeric attachment ids in
 * deform ids (deform|<slot>|<attachmentId>); TWICE uses the attachment name
 * (deform|<slot>|<attachmentName>) because it has no attachment id table.
 */
const PROPERTY = Object.freeze({
  rotate: 0, x: 1, y: 2, scaleX: 3, scaleY: 4, shearX: 5, shearY: 6,
  rgb: 8, alpha: 9, attachment: 11, deform: 12, event: 13, drawOrder: 14,
  ikConstraint: 15, transformConstraint: 16,
  pathConstraintPosition: 17, pathConstraintSpacing: 18, pathConstraintMix: 19,
});

export function animationPropertyKeys(skeleton, animationName) {
  const animation = skeleton.animationByName.get(animationName);
  if (!animation) return [];
  const keys = new Set();
  const boneIndex = (name) => skeleton.boneIndexByName.get(name);
  const slotIndex = (name) => skeleton.slotIndexByName.get(name);
  const constraintIndex = (type, name) => {
    const list = skeleton.constraints?.[type] ?? [];
    const found = list.findIndex((constraint) => constraint.name === name);
    return found < 0 ? name : found;
  };

  for (const [name, kinds] of Object.entries(animation.bones || {})) {
    const index = boneIndex(name);
    for (const kind of Object.keys(kinds)) {
      if (kind === "rotate") keys.add("b" + index + ":" + PROPERTY.rotate + "|" + index);
      else if (kind === "translate") { keys.add("b" + index + ":" + PROPERTY.x + "|" + index); keys.add("b" + index + ":" + PROPERTY.y + "|" + index); }
      else if (kind === "scale") { keys.add("b" + index + ":" + PROPERTY.scaleX + "|" + index); keys.add("b" + index + ":" + PROPERTY.scaleY + "|" + index); }
      else if (kind === "shear") { keys.add("b" + index + ":" + PROPERTY.shearX + "|" + index); keys.add("b" + index + ":" + PROPERTY.shearY + "|" + index); }
    }
  }
  for (const [name, kinds] of Object.entries(animation.slots || {})) {
    const index = slotIndex(name);
    if (kinds.attachment) keys.add("s" + index + ":" + PROPERTY.attachment + "|" + index);
    if (kinds.color) { keys.add("s" + index + ":" + PROPERTY.rgb + "|" + index); keys.add("s" + index + ":" + PROPERTY.alpha + "|" + index); }
  }
  for (const slotMap of Object.values(animation.deform || {})) {
    for (const [slotName, attachmentMap] of Object.entries(slotMap)) {
      const index = slotIndex(slotName);
      for (const attachmentName of Object.keys(attachmentMap)) keys.add("s" + index + ":" + PROPERTY.deform + "|" + index + "|" + attachmentName);
    }
  }
  if (animation.events) keys.add("g:" + PROPERTY.event);
  if (animation.drawOrder) keys.add("g:" + PROPERTY.drawOrder);
  for (const [name, groups] of Object.entries(animation.path || {})) {
    const index = constraintIndex("path", name);
    if (groups.position) keys.add("g:" + PROPERTY.pathConstraintPosition + "|" + index);
    if (groups.spacing) keys.add("g:" + PROPERTY.pathConstraintSpacing + "|" + index);
    if (groups.mix) keys.add("g:" + PROPERTY.pathConstraintMix + "|" + index);
  }
  for (const name of Object.keys(animation.ik || {})) keys.add("g:" + PROPERTY.ikConstraint + "|" + constraintIndex("ik", name));
  for (const name of Object.keys(animation.transform || {})) keys.add("g:" + PROPERTY.transformConstraint + "|" + constraintIndex("transform", name));
  return [...keys].sort();
}
