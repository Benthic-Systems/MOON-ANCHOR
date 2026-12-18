# MOON ANCHOR future self-owned Unreal sample

Keep the manifest as data. The standalone Python importer validates the manifest and returns structured content records in memory. Its command line interface can emit JSON for inspection. The importer does not create engine objects or write content into a game.

The terminal preview consumes the same validated records and renders their text in manifest order. It escapes control characters and non-ASCII text for terminal display. The preview provides a local view of the original sample without requiring Unreal.

A future self-owned Unreal project could import approved JSON records into a fixed structure and display their text in a sample scene. The import boundary should enforce the same version, path and data constraints before creating objects. Keep executable extensions outside this format.

The Python validator and importer provide independent preflight checks. An Unreal importer would need its own validation and tests. No engine integration or build exists in this scaffold.
