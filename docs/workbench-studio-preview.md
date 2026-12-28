# Workbench Studio preview

This local milestone adds **Studio preview...** to the Workbench project bar
in the desktop Mod Creator. It is intended for synthetic Spine 3.8 JSON, atlas
and image fixtures. It does not edit the project, export a bundle, install a
mod or open a game folder.

Run from a source checkout with Python 3.12 or newer and Tk available.

1. Open the desktop editor with `python -B -m moonanchor creator`.
2. Choose **Studio preview...** and select one JSON, one atlas and the image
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

The preview uses a pinned, source-only copy of TWICE v0.1.1's 44 JavaScript
runtime modules (MIT). The source manifest and every module are verified
before serving them. No npm installation is required. The CPU backend and
its minimal integration modules are included; the broader Studio UI,
private reference harnesses, and development snapshots are not.

The source tree must be present. The Studio button is omitted when the
source files are absent from packaged desktop or wheel installations.
Packaged distribution support is outside this milestone.

See the vendored source NOTICE and LICENSE for package provenance, licensing,
and integrity. The runtime is independent of the official Spine runtime;
users provide their own authorized input files.

Run the synthetic tests with `python -B -m unittest tests.test_studio_preview`.
To include the browser checks, set `STUDIO_TEST_BROWSER` to a locally
installed Chromium-family browser executable and make Node 24 available.
The test uses a withdrawn Tk window, synthetic files and a temporary browser
profile. Native file dialogs and default browser launch are mocked in the
test. No private data is required.
