// Invoked only with a synthetic, explicitly opened Workbench preview URL.
import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { withPage } from "../tools/spine-viewer/studio/harness/cdp.mjs";

const url = process.env.STUDIO_TEST_URL;
if (!url || new URL(url).hostname !== "127.0.0.1") throw new Error("A loopback preview URL is required.");
const profile = mkdtempSync(join(tmpdir(), "studio-workbench-test-"));
try {
  await withPage({ url: "about:blank", profile }, async ({ send, evaluate }) => {
    const requests = [];
    send.on("Network.requestWillBeSent", (event) => requests.push(event.request.url));
    await send("Network.enable");
    await send("Page.navigate", { url });
    const deadline = Date.now() + 60000;
    while (Date.now() < deadline && !(await evaluate('Boolean(document.body?.dataset.ready)').catch(() => false))) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    const ready = await evaluate('({ready: document.body.dataset.ready, status: document.getElementById("status").textContent})');
    if (process.env.STUDIO_TEST_MISSING || process.env.STUDIO_TEST_DIMENSION_MISMATCH
        || process.env.STUDIO_TEST_DECODED_DIMENSION_MISMATCH) {
      assert.equal(ready.ready, "error");
      if (process.env.STUDIO_TEST_DECODED_DIMENSION_MISMATCH) {
        assert.match(ready.status, /Decoded image dimensions differ from the selected header\./);
      } else {
        assert.match(ready.status, process.env.STUDIO_TEST_DIMENSION_MISMATCH
          ? /Atlas page "page\.jpg" declares 16×8; selected image is 8×16\. Select the matching image or correct the atlas\. Review Preview health, then reopen with corrected files\./
          : /Missing selected image pages: page\.png/);
      }
      assert.equal(await evaluate('document.getElementById("capture").disabled'), true);
      await evaluate('document.getElementById("close").click()');
      await new Promise((resolve) => setTimeout(resolve, 200));
      assert.ok(requests.every((request) => new URL(request).origin === new URL(url).origin));
      console.log("Synthetic rejected-preview feedback passed.");
      return;
    }
    assert.equal(ready.ready, "true", JSON.stringify(ready));
    const downloads = join(profile, "downloads");
    mkdirSync(downloads);
    await send("Page.setDownloadBehavior", { behavior: "allow", downloadPath: downloads });
    const result = await evaluate(`(async () => {
      const byId = (id) => document.getElementById(id);
      const pixels = () => Array.from(byId("frame").getContext("2d").getImageData(0, 0, 384, 384).data);
      const initial = pixels();
      byId("play").click();
      await new Promise((resolve) => setTimeout(resolve, 350));
      byId("play").click();
      const played = Number(byId("time").value);
      byId("time").value = "0.75";
      byId("time").dispatchEvent(new Event("input"));
      const scrubbed = Number(byId("time").value);
      const changed = pixels().some((v, i) => v !== initial[i]);
      byId("capture").click();
      return { played, scrubbed, changed, visible: initial.some((v, i) => i % 4 === 3 && v > 0) };
    })()`);
    const pngPath = join(downloads, "studio-preview.png");
    const downloadDeadline = Date.now() + 10000;
    while (!existsSync(pngPath) && Date.now() < downloadDeadline) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    assert.ok(existsSync(pngPath), "browser saved the PNG");
    const png = readFileSync(pngPath);
    assert.deepEqual(Array.from(png.subarray(0, 8)), [137, 80, 78, 71, 13, 10, 26, 10]);
    assert.equal(png.toString("ascii", 12, 16), "IHDR");
    assert.equal(png.readUInt32BE(16), 384);
    assert.equal(png.readUInt32BE(20), 384);
    const closed = await evaluate(`(async () => {
      document.getElementById("close").click();
      await new Promise((resolve) => setTimeout(resolve, 200));
      return { status: document.getElementById("status").textContent,
        disabled: document.getElementById("capture").disabled };
    })()`);
    assert.ok(result.visible && result.changed, "synthetic frame renders and scrub changes it");
    assert.ok(result.played > 0, "playback advances");
    assert.equal(result.scrubbed, .75);
    assert.equal(closed.status, "Preview closed.");
    assert.equal(closed.disabled, true);
    assert.ok(requests.every((request) => new URL(request).origin === new URL(url).origin),
      "preview requests stay on loopback");
    console.log("Synthetic Workbench preview browser checks passed.");
  });
} finally {
  try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch {}
}
