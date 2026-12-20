# Sample third-party plugin

This example shows a community adapter package written against only the
public `moonanchor` API:

- `SampleProfile` implements `GameProfile` and returns an in-memory asset
  source.
- `SampleCodec` implements `Codec` for a canonical synthetic two-file bundle.
- `SampleSetTitleHandler` implements `OperationHandler` plus the optional
  `conflict_key()` and `describe_change()` capabilities.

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

When packaged with a `moonanchor.plugins` entry point pointing at
`sample_plugin:register` (see
[docs/adapter-authors.md](../../docs/adapter-authors.md)), installed
metadata can be inspected without executing plugin code:

```powershell
python -B -m moonanchor plugins list
```

See [docs/adapter-authors.md](../../docs/adapter-authors.md) for the complete
adapter author guide and compatibility checklist.
