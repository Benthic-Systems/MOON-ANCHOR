# MOON ANCHOR

MOON ANCHOR is a content modding project intended for Fate/EXTRA Record. Its current self-owned sample includes a JSON manifest format, an original lantern example, and a local Python validator.

## Project status

The first milestone covers manifest validation and automated tests. An Unreal sample project and content importer are planned. The current scaffold does not load mods into a game or execute mod code. Fate/EXTRA Record compatibility remains unverified. Integration would require a supported route or written permission and safe, authorized validation.

## Getting started

Use Python 3.12 or newer. No third-party packages are required.

From the repository root, validate the example.

```powershell
python -B validate.py examples/lantern/manifest.json
```

Run the test suite.

```powershell
python -B -m unittest discover -s tests
```

Successful validation reports the format version and number of content files checked. Invalid input produces an error and a nonzero exit code.

## Manifest format

The sample manifest has three fields.

| Field | Requirements |
| --- | --- |
| `format_version` | The string `1.0.0` |
| `id` | A lowercase slug starting with a letter |
| `content` | 1 to 100 relative JSON paths |

Content files contain only nonempty `title` and `description` strings, each up to 2,000 characters. JSON files are limited to 64 KiB. The validator rejects unsafe paths, links, reserved Windows names, duplicate keys, and unsupported versions.

## Repository layout

- [validate.py](validate.py) checks manifests and content files locally.
- [examples/lantern](examples/lantern) contains the original sample mod.
- [tests](tests) contains the automated validation tests.
- [SCOPE.md](SCOPE.md) defines the milestone and boundaries.
- [ARCHITECTURE.md](ARCHITECTURE.md) outlines the future self-owned Unreal sample.

