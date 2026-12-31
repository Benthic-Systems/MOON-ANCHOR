import assert from "node:assert/strict";
import { cp, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = new URL("../moonanchor/studio_assets/", import.meta.url);
async function importSource(relativePath) {
  const source = await readFile(new URL(relativePath, root), "utf8");
  return import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
}

const { assertStudioAtlas, createNativeManifest } = await importSource("library/native-manifest.js");
const { parseAtlas } = await importSource("vendor/twice-0.1.1/src/atlas/atlas.js");

for (const size of ["0,16", "16,-1", "Infinity,16"]) {
  const atlas = parseAtlas(`page.png\nsize: ${size}\n`);
  assert.equal(atlas.hasErrors, true, `page size ${size} must be rejected`);
  assert.ok(atlas.diagnostics.some((item) => item.code === "ATLAS_PAGE_SIZE_INVALID"));
  assert.throws(() => assertStudioAtlas(atlas), (error) => error.code === "STUDIO_ATLAS_INVALID");
}
assert.doesNotThrow(() => assertStudioAtlas(parseAtlas("page.png\nsize: 4096,4096\n")));
for (const size of ["1.5,16", "4097,1", "1,999999999"]) {
  assert.throws(
    () => assertStudioAtlas(parseAtlas(`page.png\nsize: ${size}\n`)),
    (error) => error.code === "STUDIO_ATLAS_PAGE_SIZE_LIMIT",
    `page size ${size} must be rejected by the Studio preview contract`,
  );
}

for (const version of ["4.0.00", "3.7.99", "3.8", null]) {
  assert.throws(
    () => createNativeManifest({
      id: "synthetic", skeletonFile: "skeleton.json", atlasFile: "character.atlas",
      skeletonJson: { skeleton: { spine: version } },
    }),
    (error) => error.code === "NATIVE_SPINE_VERSION_UNSUPPORTED",
    `runtime version ${version} must be rejected`,
  );
}
assert.equal(createNativeManifest({
  id: "synthetic", skeletonFile: "skeleton.json", atlasFile: "character.atlas",
  skeletonJson: { skeleton: { spine: "3.8.99" } },
}).spineVersion, "3.8.99");

const temporary = await mkdtemp(join(tmpdir(), "moon-anchor-studio-test-"));
try {
  await writeFile(join(temporary, "package.json"), '{"type":"module"}');
  await cp(new URL("../moonanchor/studio_assets/vendor/twice-0.1.1/src", import.meta.url), join(temporary, "src"), { recursive: true });
  const { parseSkeletonJson } = await import(pathToFileURL(join(temporary, "src/model/index.js")));
  const parsed = parseSkeletonJson({ skeleton: { spine: "4.0.00" }, bones: [] });
  assert.equal(parsed.ok, false);
  assert.ok(parsed.diagnostics.some((item) => item.code === "SKELETON_VERSION_UNSUPPORTED"));
} finally {
  await rm(temporary, { recursive: true, force: true });
}

console.log("studio_hardening.mjs: atlas page bounds and native Spine version checks passed");
