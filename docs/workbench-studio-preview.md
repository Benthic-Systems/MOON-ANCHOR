# Workbench Studio preview

> Packaging statements on this page describe merged `main` source after `v1.14.0`. The published `v1.14.0` artifacts do not include these Studio changes; a separately versioned release is pending.

**Studio preview** appears on the Workbench project bar
in the desktop Mod Creator. It is intended for synthetic Spine 3.8 JSON, atlas
and image fixtures. It does not edit the project, export a bundle, install a
mod or open a game folder.

Use Python 3.12 or newer with Tk available, or the supported Windows
desktop package.

1. Open the desktop editor with `python -B -m moonanchor creator`.
2. Choose **Studio preview** and select one JSON, one atlas and the image
   pages named by the atlas. Confirm the read-only preview prompt.
3. In the browser, choose an animation, play or pause, scrub the time slider,
   and use **Capture PNG** to download the current frame. Choose **Close
   preview** when finished.

Only the selected files are read. The preview uses in-memory snapshots and
serves them by opaque identifiers through a short-lived loopback server. It
does not resolve atlas names against the filesystem. Missing or extra pages
produce an error. Closing Workbench closes the session. The browser also
attempts to close it when the page is left, and the server expires after
15 minutes. Browser downloads occur only when
the user requests a capture. The input limits are 16 MiB per file, 64 MiB
total and 16 image pages. PNG, JPEG and WebP are accepted.
Decoded images are limited to 4096 pixels per side and 16,777,216 pixels total.
Atlas pages use the stored pixel grid: EXIF display orientation is ignored
so that page dimensions and region coordinates match the encoded texture.

The wheel, source distribution and Windows desktop package include the
inspectable TWICE v0.1.1 source snapshot, containing 44 JavaScript
runtime modules (MIT). The source manifest, every module, integration
files and notices are verified before serving them. The Studio action is
disabled with a package verification hint if verification fails. No npm installation or runtime download is
required. The CPU backend and its integration modules are included.

See `moonanchor/studio_assets/vendor/twice-0.1.1/NOTICE.md` and `LICENSE` for provenance, licensing,
and integrity. The runtime is independent of the official Spine runtime;
users provide their own authorized input files.

Run the synthetic tests with `python -B -m unittest tests.test_studio_preview`.
To include the browser checks, set `STUDIO_TEST_BROWSER` to a locally
installed Chromium-family browser executable and make Node 24 available.
The test uses a withdrawn Tk window, synthetic files and a temporary browser
profile. It checks an actual PNG download. Native file dialogs and default
browser launch are mocked in the automated test. No private data is required.

## Diagnostic scope

The preview checks the Spine version, skeleton and atlas parser diagnostics,
selected page names and declared image dimensions. Structural errors stop
loading. Current-frame render diagnostics can indicate a partial preview,
including missing atlas regions. The health list is capped at 30 entries.
Checks do not certify every animation, skin or frame. Select matching files
and reopen the preview after correcting an issue.

Run `python -B -m moonanchor creator --check-studio` to verify packaged
resources. See [synthetic acceptance matrix](studio-synthetic-acceptance.md)
for test commands and limitations.
