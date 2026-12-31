// Resolve the packaged runtime exactly as the browser import map does.
export function resolve(specifier, context, nextResolve) {
  if (specifier === "@benthic-systems/twice") {
    return { url: new URL("../moonanchor/studio_assets/vendor/twice-0.1.1/src/index.js", import.meta.url).href, shortCircuit: true };
  }
  return nextResolve(specifier, context);
}
