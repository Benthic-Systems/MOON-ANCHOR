# Adapter author guide

MOON ANCHOR keeps game-specific behavior behind small versioned protocols in
`moonanchor/contracts.py`. The core package uses only the Python standard
library.

## API version and stability

- Adapters declare `api_version = API_VERSION` (currently `1`).
- `AdapterRegistry` rejects adapters with a mismatched `api_version`, invalid
  identifiers, duplicate registrations, and objects missing required methods.
- Within `API_VERSION = 1`, compatible additions are optional capabilities
  that existing adapters do not need to implement. Breaking protocol changes
  require a new `API_VERSION` and a documented migration.
- `OperationHandler` requires `op`, `codec_id`, `api_version`, `validate()`,
  and `apply()`.
- `OperationConflictHandler` is an optional capability adding
  `conflict_key(operation) -> str`.
- `OperationDiagnosticHandler` is an optional capability adding
  `describe_change(operation, before, after) -> str` for build and preflight
  reports.

## Registering adapters

Use an `AdapterRegistry` to register profiles, codecs, and operation handlers:

```python
from moonanchor import API_VERSION, AdapterRegistry, ContractError

registry = AdapterRegistry()
registry.register_codec(my_codec)
registry.register_operation(my_handler)
```

A codec declares `codec_id` and `api_version` and implements:

- `decode(bundle: AssetBundle) -> object`
- `encode(value: object, original: AssetBundle) -> AssetBundle`

A profile declares `profile_id` and `api_version` and implements
`asset_source() -> AssetSource`. An asset source implements `list_assets()` and
`read_asset(path)`.

## Codec conformance

Every codec must prove a lossless no-op round trip before edits are trusted.
Tests should call `check_codec_roundtrip(codec, bundle)` with synthetic fixture
bundles. The re-encoded bundle must preserve its file set and round-trip bytes
exactly, or use an explicit `semantic_compare` check if the codec intentionally
normalizes representation. Use `MemoryAssetSource` for synthetic pipeline
tests that never touch an installed game.

## Operation conflict locations

Handlers may optionally implement `conflict_key(operation)` returning a stable,
non-empty string that identifies the logical edit location inside the
operation's target, such as one DataTable cell or one localization key. During
a build, two operations with the same target and conflict key are rejected with
both operation indexes and the location description before either operation is
applied. Return values must be deterministic and must distinguish locations
that can be edited independently.

Handlers without `conflict_key` remain valid `OperationHandler` implementations;
only exact duplicate operations and target codec conflicts are checked for
them. Structurally invalid or raising conflict keys are reported as build
errors.

## Operation change descriptions

Handlers may optionally implement `describe_change(operation, before, after)`
returning a short, non-empty, human-readable description of the resolved edit,
such as the old and new values of one cell or localized string. The pipeline
passes the decoded model before applying the operation and the value returned
by `apply()` (which may be the same object for a no-op). Build and preflight
reports include the description beneath the operation line:

```text
  1. datatable.set_cell -> Record/Content/Test/DT_Test.uasset [changed]
     row 'Alpha' property 'Level' array_index 0: 5 -> 9
```

Descriptions are deterministic display text, not executable content, and are
terminal-escaped when rendered. They should not mutate the model arguments.
Handlers without `describe_change` remain valid; their reports still show the
operation's `[changed]` or `[unchanged]` state. Non-callable hooks, empty or
non-string results, and exceptions raised by `describe_change` are reported as
build errors with the operation index and target.

## Security rules

- Never execute mod content during validation, inspection, building, or
  adapter registration.
- Keep secrets, encryption keys, extracted assets, and decompiled scripts out
  of the repository and out of test fixtures. Tests use synthetic data only.
- Treat archive paths, external tools, and cached metadata as untrusted input:
  validate paths, resolve links safely, bound sizes, and redact keys from error
  messages.
- Optional external tools such as `repak` belong behind adapters and must not
  be required by the core.
