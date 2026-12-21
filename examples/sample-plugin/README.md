# Sample third-party plugin

This example shows a community adapter package written against only the
public `moonanchor` API:

- `SampleProfile` implements `GameProfile` and returns an in-memory asset
  source.
- `SampleCodec` implements `Codec` for a canonical synthetic two-file bundle.
- `SampleSetTitleHandler` implements `OperationHandler` plus the optional
  `conflict_key()` and `describe_change()` capabilities.

## Run from the repository

Run it from the repository root with no installed game and no third-party
packages:

```powershell
python -B examples\sample-plugin\sample_plugin.py
```

The demo checks codec conformance, runs `preflight_mod()` and `build_mod()`
against a temporary synthetic manifest, and prints both reports. It writes
only inside a temporary directory that is removed automatically. `sample.meta`
must be canonical compact sorted-key JSON with finite values; the codec
rejects other inputs with `ContractError`.

## Build, install, and inspect

`pyproject.toml` packages `sample_plugin.py` as the
`moonanchor-sample-plugin` wheel and advertises
`sample = "sample_plugin:register"` in the `moonanchor.plugins` entry point
group. From the repository root, with `moonanchor` installed (see the main
[README](../../README.md#install)):

```powershell
python -m pip install --upgrade build
python -m build examples\sample-plugin --outdir dist\sample-plugin
python -m pip install .\dist\sample-plugin\moonanchor_sample_plugin-0.1.0-py3-none-any.whl
python -B -m moonanchor plugins list
python -B -m moonanchor plugins list --json
```

The text listing reports one installed entry point without importing plugin
code:

```text
Plugin group: moonanchor.plugins
Installed entry points: 1
  sample: sample_plugin:register (moonanchor-sample-plugin 0.1.0)
```

Pass `--plugins` to `moonanchor build` or `moonanchor preflight` to load
installed `moonanchor.plugins` entry points into the Record registry before
running:

```powershell
python -B -m moonanchor preflight path\to\manifest.json --plugins
```

Without `--plugins`, the CLI never loads plugin code. The synthetic
`sample.profile` and `sample.pair` targets are exercised by the standalone
demo above; the CLI always runs with the Record profile and adds plugin codecs
and operation handlers to the Record registry. Uninstall the example package
with `python -m pip uninstall moonanchor-sample-plugin`.

The plugin API is in community beta; see
[docs/compatibility.md](../../docs/compatibility.md#plugin-api-stability-and-beta-status)
and the complete [adapter author guide](../../docs/adapter-authors.md) for the
packaging, compatibility checklist, and API stability details.

## Compatibility tests

Copyable author-side compatibility tests live in
[`tests/test_plugin_compatibility.py`](tests/test_plugin_compatibility.py).
Run the reference copy from the repository root:

```powershell
python -B examples\sample-plugin\tests\test_plugin_compatibility.py
```

The file uses only documented public `moonanchor` imports and covers the
`register(registry)` entry point, adapter protocols, the pinned adapter
`API_VERSION`, registry rejection of mismatched versions, codec round-trip
conformance, and a synthetic preflight/build. It also loads the installed
entry point and compares its registrations with `register(registry)` when the
plugin distribution is installed (the check is skipped otherwise) and fails
when that distribution declares no entry point for the plugin module. The
entry point is loaded in a clean interpreter without the source checkout on
`sys.path`, so a wheel that omits the plugin module fails instead of importing
the source tree; its result is exchanged through a temporary JSON file and its
diagnostic output is decoded leniently, so plugin output during import or
registration cannot interfere. Copy it
into your plugin repository, replace `sample_plugin`, `DISTRIBUTION_NAME`,
and the synthetic target/bundle, and run it against each MOON ANCHOR minor
release in CI.
