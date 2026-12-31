import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { inspectInputs, issueText } from "../moonanchor/studio_assets/workbench-preview/health.js";
import { createTwiceBackend } from "../moonanchor/studio_assets/backends/twice-backend.js";

const fixture = new URL("./fixtures/studio-synthetic/", import.meta.url);
const skeleton = JSON.parse(readFileSync(new URL("figure.json", fixture), "utf8"));
const atlas = readFileSync(new URL("figure.atlas", fixture), "utf8");
const pages = [{name: "body.png", dimensions: [16,16]}, {name: "hand.png", dimensions: [8,8]}];
const codes = (result) => result.issues.map((issue) => issue.code);
assert.equal(inspectInputs(skeleton, atlas, pages).valid, true);
assert.ok(codes(inspectInputs(skeleton, atlas, pages.slice(0,1))).includes("PAGE_NOT_SELECTED"));
assert.ok(codes(inspectInputs(skeleton, atlas, [...pages, {name:"extra.png"}])).includes("PAGE_NOT_IN_ATLAS"));
assert.ok(codes(inspectInputs(skeleton, atlas, [pages[0], {name:"hand.png", dimensions:[8,9]}])).includes("PAGE_SIZE_MISMATCH"));
const wrongVersion = structuredClone(skeleton);
wrongVersion.skeleton.spine = "4.1.0";
assert.equal(inspectInputs(wrongVersion, atlas, pages).valid, false);
assert.ok(codes(inspectInputs(wrongVersion, atlas, pages)).includes("SKELETON_VERSION_UNSUPPORTED"));
assert.ok(codes(inspectInputs(skeleton, atlas.replace("xy: 0,0", "xy: 99,0"), pages)).includes("ATLAS_REGION_OUT_OF_BOUNDS"));
assert.ok(codes(inspectInputs(skeleton, "", pages)).includes("ATLAS_NO_PAGES"));
assert.match(issueText({code:"RENDER_REGION_MISSING", message:"bad\nname"}), /bad name.*Check the attachment/);

const backend = createTwiceBackend({width:32, height:32});
await backend.init();
const textures = new Map(pages.map(({name, dimensions:[width,height]}) =>
  [name, {width, height, data:new Uint8ClampedArray(width*height*4).fill(255), pma:false}]));
await backend.load({skeletonJson:skeleton, atlasText:atlas, pages:textures});
assert.deepEqual(backend.animations(), ["swing", "rest"]);
backend.render();
const initial = backend.capture().data;
assert.ok(initial.some((v,i) => i%4 === 3 && v > 0));
backend.setTrackTime(0, .75);
backend.render();
assert.ok(backend.capture().data.some((v,i) => v !== initial[i]));
backend.setTrack(0, "rest");
assert.equal(backend.duration("rest"), 2);
backend.dispose();

const missing = structuredClone(skeleton);
missing.skins[0].attachments.hand.tip.path = "absent";
const partial = createTwiceBackend({width:32,height:32});
await partial.init();
await partial.load({skeletonJson:missing, atlasText:atlas, pages:textures});
assert.ok(partial.diagnostics().renderEntries.some((entry) => entry.code === "RENDER_REGION_MISSING"));
partial.dispose();
console.log("Synthetic Studio health, atlas and playback checks passed.");
