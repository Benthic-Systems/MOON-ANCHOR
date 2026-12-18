# MOON ANCHOR

MOON ANCHOR is a small, self-owned sample for describing content-only mods. It currently validates a manifest and an original example data file. It does not load mods into a game.

## Run locally

From this directory, run `python -B validate.py examples/lantern/manifest.json`.
Run the tests with `python -B -m unittest discover -s tests`.
Only Python's standard library is needed. A successful validation prints the declared version and checked content count. Errors return a nonzero exit code.

## Manifest format

The sample format uses exactly `format_version` (the string `1.0.0`), `id` (a lowercase slug), and `content` (1–100 relative JSON paths). Paths use lowercase letters, digits, underscores, hyphens and forward slashes. Absolute paths, traversal, links and reserved Windows names are rejected. Each content JSON object must contain only nonempty `title` and `description` strings, each up to 2,000 characters. JSON files are limited to 64 KiB.

The validator checks structure and local files. It does not execute content or establish game compatibility. Use Python 3.12 or newer.

See [scope](SCOPE.md) for the milestone and [architecture](ARCHITECTURE.md) for the future Unreal sample design.
