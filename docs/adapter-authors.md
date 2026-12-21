# Adapter author guide

MOON ANCHOR keeps game-specific behavior behind small versioned protocols in
`moonanchor/contracts.py`. The core package uses only the Python standard
library.

## API version and stability

- Adapters declare `api_version = API_VERSION` (currently `1`). The value
  must be an integer; booleans and floats such as `True` or `1.0` are
  rejected.
- `AdapterRegistry` rejects adapters with a mismatched `api_version`, invalid
  identifiers, duplicate registrations, and objects missing required methods.
- Within `API_VERSION = 1`, compatible additions are optional capabilities
  that existing adapters do not need to implement. Breaking protocol changes
  require a new `API_VERSION` and a documented migration.
- Deprecated plugin-facing API or behavior is announced in `CHANGELOG.md`
  and this guide, stays functional for at least one subsequent minor release,
  and is removed only with a new `API_VERSION` and documented migration.
  Optional capabilities never become required within `API_VERSION = 1`.
- `OperationHandler` requires `op`, `codec_id`, `api_version`, `validate()`,
  and `apply()`.
- `OperationConflictHandler` is an optional capability adding
  `conflict_key(operation) -> str`.
- `OperationDiagnosticHandler` is an optional capability adding
  `describe_change(operation, before, after) -> str` for build and preflight
  reports.
- `OperationPayloadHandler` is an optional capability adding
  `apply_with_payloads(value, operation, payloads) -> object`. When a handler
  provides it, build and preflight call it instead of `apply()` and pass a
  read-only mapping of manifest-declared, size- and SHA-256-verified payload
  paths to bytes (empty when the manifest has no payloads).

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

## Packaging plugins with entry points

Installed third-party packages can advertise a plugin registration callable
through the `moonanchor.plugins` entry point group
(`PLUGIN_ENTRY_POINT_GROUP`). The
[example plugin](../examples/sample-plugin/pyproject.toml) uses this complete
`pyproject.toml`:

```toml
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "moonanchor-sample-plugin"
version = "0.1.0"
description = "Installable example of a third-party MOON ANCHOR adapter plugin."
readme = "README.md"
requires-python = ">=3.12"
license = "MIT"
dependencies = ["moonanchor>=1.4.0,<2"]

[project.entry-points."moonanchor.plugins"]
sample = "sample_plugin:register"

[tool.setuptools]
py-modules = ["sample_plugin"]
```

The target must resolve to a callable `register(registry)` that registers
adapters through the public `AdapterRegistry` methods, as demonstrated by
`register(registry)` in the
[example plugin](../examples/sample-plugin/sample_plugin.py). Load installed
plugins explicitly:

```python
from moonanchor import AdapterRegistry, ContractError, PLUGIN_ENTRY_POINT_GROUP

registry = AdapterRegistry()
try:
    loaded = registry.load_plugin_entry_points(PLUGIN_ENTRY_POINT_GROUP)
except ContractError as exc:
    print(f"plugin load failed: {exc}")
```

`load_plugin_entry_points(group=...)` discovers entry points through
`importlib.metadata`, validates each entry point name, processes them in
sorted name order, and calls each `register(registry)`. Registration is
atomic: if discovery, loading, or registration fails for any entry point, all
adapters added by that call are removed and `ContractError` names the failing
entry point. Custom groups must be ASCII identifiers of at most 128 characters
(letters, digits, dots, underscores, dashes). Calling this method is explicit
opt-in execution of installed third-party code; the core never loads entry
points automatically and still validates every adapter's `api_version`,
identifiers, and required methods through `AdapterRegistry`. Plugins should
not perform network access or game file changes during `register`.

### Minimal plugin

The smallest useful plugin registers one codec and one operation handler. Save
this as `greeting_plugin.py`:

```python
from moonanchor import API_VERSION, AssetBundle, ContractError


class GreetingCodec:
    codec_id = "community.greeting"
    api_version = API_VERSION

    def decode(self, bundle):
        if set(bundle.files) != {"greeting.txt"}:
            raise ContractError("greeting bundle must contain only greeting.txt")
        return bundle.read("greeting.txt").decode("utf-8")

    def encode(self, value, original):
        if not isinstance(value, str):
            raise ContractError("greeting value must be a string")
        return AssetBundle({"greeting.txt": value.encode("utf-8")})


class SetGreetingHandler:
    op = "community.set_greeting"
    codec_id = GreetingCodec.codec_id
    api_version = API_VERSION

    def validate(self, operation):
        if operation.op != self.op:
            raise ContractError(f"expected a {self.op!r} operation")
        if set(operation.params) != {"text"}:
            raise ContractError(f"{self.op} requires exactly one 'text' parameter")
        if not isinstance(operation.params["text"], str):
            raise ContractError("'text' must be a string")

    def apply(self, value, operation):
        self.validate(operation)
        return operation.params["text"]


def register(registry):
    registry.register_codec(GreetingCodec())
    registry.register_operation(SetGreetingHandler())
```

Declare it in `pyproject.toml` with the entry point shown above
(`greeting = "greeting_plugin:register"`), then use it like any built-in
adapter:

```python
from moonanchor import (
    AdapterRegistry,
    AssetBundle,
    MemoryAssetSource,
    preflight_mod,
)
from greeting_plugin import register

registry = AdapterRegistry()
register(registry)  # or registry.load_plugin_entry_points() when installed
source = MemoryAssetSource(
    {"Greeting/Example.txt": AssetBundle({"greeting.txt": b"hello"})}
)
# preflight_mod(manifest, source, registry) for a manifest containing:
# {"op": "community.set_greeting", "target": "Greeting/Example.txt",
#  "params": {"text": "hello beta"}}
```

The handler receives the value returned by the codec's `decode()`, and its
`apply()` result is passed back to `encode()`. The full
[example plugin](../examples/sample-plugin) adds a game profile, conflict and
diagnostic hooks, a runnable demo, packaging, and an installable entry point.

### Inspecting installed plugins

Plugin authors and users can inspect installed entry point metadata without
loading plugin code:

```python
from moonanchor import discover_plugin_entry_points

for entry in discover_plugin_entry_points():
    print(entry.name, entry.value, entry.distribution_name, entry.distribution_version)
```

The CLI equivalent lists the same metadata sorted by name:

```powershell
python -B -m moonanchor plugins list
python -B -m moonanchor plugins list --group moonanchor.plugins --json
```

Discovery validates the group, entry point names, duplicates, entry point
groups, and value metadata through `importlib.metadata` and never calls
`EntryPoint.load()` or imports plugin modules. A distribution whose metadata contains control
characters has that field omitted rather than rendered raw.

`moonanchor build` and `moonanchor preflight` accept an explicit `--plugins`
flag that loads installed `moonanchor.plugins` entry points into the Record
registry before running, in addition to the built-in Record adapters. Without
`--plugins` the CLI never loads installed plugin code. If any entry point fails
to load or register, the command fails and all adapters added by that call are
rolled back; duplicate registration of a built-in adapter is rejected.

### End-to-end walkthrough: build and install the example plugin

From the repository root, with `moonanchor` installed in the active
environment (see [README Install](../README.md#install)), package the example
plugin, install its wheel, and inspect the installed metadata:

```powershell
python -m pip install --upgrade build
python -m build examples\sample-plugin --outdir dist\sample-plugin
python -m pip install .\dist\sample-plugin\moonanchor_sample_plugin-0.1.0-py3-none-any.whl
python -B -m moonanchor plugins list
python -B -m moonanchor plugins list --json
```

The metadata listing succeeds without importing `sample_plugin`:

```text
Plugin group: moonanchor.plugins
Installed entry points: 1
  sample: sample_plugin:register (moonanchor-sample-plugin 0.1.0)
```

Load the installed plugin into the Record registry with the explicit CLI flag:

```powershell
python -B -m moonanchor preflight path\to\manifest.json --plugins
python -B -m moonanchor build path\to\manifest.json --stage stage\my-mod --plugins
```

The CLI always uses the Record profile, so the example's synthetic
`sample.profile` and `sample.pair` bundle are run through the standalone demo
shown below; inside the CLI, the plugin's codecs and operation handlers are
added alongside the built-in Record adapters. Verify a plugin's registration
and pipeline end to end in Python with `AdapterRegistry.load_plugin_entry_points()`,
`preflight_mod()`, and `build_mod()` against synthetic fixtures.

Remove the example package from the environment with
`python -m pip uninstall moonanchor-sample-plugin`.

### Troubleshooting plugin loading

`moonanchor plugins list` only reads metadata: a listed plugin can still fail
to import or register. Exercise the real path with `--plugins` or
`AdapterRegistry.load_plugin_entry_points()`.

| Message | Likely cause | Fix |
| --- | --- | --- |
| `invalid plugin entry point name ...` | Name has leading/trailing whitespace or control characters | Rename the entry point in `pyproject.toml` |
| `duplicate plugin entry point name ...` | Two installed distributions declare the same entry point name | Rename one entry point |
| `plugin entry point 'x' failed to load: ...` | Import error, missing dependency, or syntax error in the plugin module | Run `python -c "import your_module"` in the same environment |
| `plugin entry point 'x' must load a callable register(registry)` | The entry point target is not callable | Point it at the `register` function |
| `plugin entry point 'x' failed to register: ... already registered` | Adapter identifier collides with a built-in or another plugin | Use a unique identifier |
| `... requires adapter API version N; registry supports version M` | Plugin targets a different adapter API | Install a compatible plugin or MOON ANCHOR release |
| `unknown operation: 'your.op'` | `--plugins` omitted, plugin not installed here, or entry point not discovered | Install it, pass `--plugins`, and check `plugins list` |
| `cannot discover plugin entry points for group ...` | Broken installed metadata | Reinstall the offending distribution |

Plugin profiles are registered like any other adapter, but the CLI always runs
with the built-in Record profile; profiles are mainly useful from Python code.

### Plugin compatibility tests

Copy the author-side compatibility test template from
[`examples/sample-plugin/tests/test_plugin_compatibility.py`](../examples/sample-plugin/tests/test_plugin_compatibility.py)
into your plugin repository and adapt `DISTRIBUTION_NAME`, the synthetic
target, and the bundle. Run the reference copy from a repository checkout:

```powershell
python -B examples\sample-plugin\tests\test_plugin_compatibility.py
```

The template uses only documented public imports and checks the
`register(registry)` entry point, a pinned supported adapter `API_VERSION`,
registry rejection of mismatched versions, runtime protocol conformance,
optional capability detection, codec lossless round trips with
`check_codec_roundtrip()`, a synthetic manifest through `preflight_mod()`
and `build_mod()`, and, when the plugin distribution is installed, its entry
point loaded in a clean interpreter without the source checkout on `sys.path`
(so a wheel that omits the plugin module fails instead of importing the source
tree; the result is read from a temporary JSON file and diagnostic output is
decoded leniently so plugin output does not interfere). Run your adapted tests against every MOON ANCHOR minor release in CI. The repository's own
[`tests/test_plugin_compatibility.py`](../tests/test_plugin_compatibility.py)
adds installed distribution metadata, explicit CLI `--plugins` loading and
rollback, public plugin API contract checks, and an end-to-end CLI build using
the installed sample plugin.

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

Handlers whose edit locations form a hierarchy may also implement
`conflict_path(operation)` returning a non-empty tuple of hashable path tokens
(or `None` when the operation has no comparable path). The pipeline indexes
these paths per target and rejects parent/child or identical path overlaps in
linear time, with both operation indexes. Tokens are canonical within a codec
and target, so handlers sharing a codec must use the same path schema.

For arbitrary pairwise location rules, handlers may implement
`conflicts_with(operation, other_operation)` returning a boolean. The pipeline
checks both handlers from two operations on the same target symmetrically,
always passing each hook its own operation first, and calls same-handler hooks
in both directions, so conflicting results do not depend on manifest order. When an operation also implements `conflict_path()`,
indexed path checks run first and pairwise `conflicts_with()` checks still run
against all earlier operations on the target, including other pathful ones. A hook that cannot compare another handler's
operation should return `False`; raising or returning a non-boolean for a
foreign operation is treated as no match, while invalid results on a handler's
own operation are reported as build errors. Non-callable hooks, invalid path
tokens, and exceptions from `conflict_path` are reported as build errors.
Handlers without these hooks still use exact conflict-key matching.

Handlers without `conflict_key` remain valid `OperationHandler` implementations;
only exact duplicate operations and target codec conflicts are checked for
them. Structurally invalid or raising conflict keys are reported as build
errors. The built-in `raw.replace_asset` handler returns the whole-target
location `raw asset bundle`, and the built-in `mcpk.replace_entry` handler
returns `mcpk entry <dir_hash>:<name_hash>`.

## Payload-aware operations

Handlers that need opaque source payload bytes may implement the optional
`OperationPayloadHandler` capability:

```python
def apply_with_payloads(self, value, operation, payloads):
    ...
```

`payloads` maps every manifest-declared payload path to its verified bytes and
is read-only. The pipeline loads and verifies declarations from manifest format
`1.2.0` before applying any operation, then calls `apply_with_payloads()`
instead of `apply()` when the method is present. `apply()` must still exist to
satisfy `OperationHandler`; built-in `RawReplaceAssetHandler.apply()` and
`McpkReplaceEntryHandler.apply()` reject direct calls that lack
pipeline-verified payloads. Treat payloads as opaque
data: never execute or render them, return errors for missing/undeclared
payload names or unsupported shapes, and keep result values immutable.
Non-callable `apply_with_payloads` attributes are reported as build errors.

## Multi-file opaque asset packs

Handlers that install multiple opaque asset files from verified payload bytes
may implement the optional `OperationAssetPackHandler` capability:

```python
def apply_asset_pack(self, operation, payloads):
    return {"Sub/Asset.uasset": b"...", "Sub/Asset.uexp": b"..."}
```

The method receives the operation and the read-only mapping of manifest-
declared, size- and SHA-256-verified payload paths to bytes (empty when the
manifest has no payloads). It returns a non-empty mapping of safe paths
relative to the operation target prefix to exact output bytes; the pipeline
stages each file at `<target>/<relative path>`. Because these handlers produce
their own target files, the operation target does not need to exist in the
asset source, so packs can add new asset packages as well as replace existing
ones. The handler's `apply()` method must still exist to satisfy
`OperationHandler`; built-in pack handlers reject direct calls lacking
pipeline-verified payloads.

The pipeline validates returned relative paths, byte values, case collisions,
and global staged path collisions, and reports `asset pack: N file(s), M bytes`
as the operation description. Handlers own format parsing and bounds (the
built-in `RawAssetPackHandler` enforces strict ZIP limits); treat payloads as
opaque data and never execute or render them. Non-callable
`apply_asset_pack` attributes are reported as build errors. This optional
capability stays within `API_VERSION = 1`.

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

## Compatibility checklist and example plugin

A complete runnable third-party plugin lives in
[`examples/sample-plugin`](../examples/sample-plugin): the installable
`pyproject.toml` declares the `moonanchor.plugins` entry point, and
`sample_plugin.py` defines a profile, a codec, and an operation handler using
only the public `moonanchor` imports, then checks codec conformance and runs
preflight/build against a temporary synthetic manifest. Run it from the
repository root:

```powershell
python -B examples\sample-plugin\sample_plugin.py
```

When contributing an adapter, verify this checklist:

- Import only the documented public API (`moonanchor` and, for optional
  Record helpers, `moonanchor.adapters.record`); do not depend on private
  modules or attributes.
- Declare `api_version = API_VERSION`, a lowercase valid identifier, and every
  required attribute/method for the adapter kind (`profile_id`/`asset_source`,
  `codec_id`/`decode`/`encode`, `op`/`codec_id`/`validate`/`apply`).
- Keep `decode()` and `encode()` lossless for unchanged values and prove it
  with `check_codec_roundtrip()`; provide an optional `snapshot(value)` method
  if decoded values cannot be copied with `copy.deepcopy`.
- Treat `validate()` as schema-only and `apply()` as immutable: do not mutate
  the decoded input value. Return equal structures for no-op edits so reports
  mark them `[unchanged]`.
- Optional capabilities are independent. Handlers without `conflict_key()`,
  `conflict_path()`, `conflicts_with()`, `describe_change()`,
  `apply_with_payloads()`, or any combination remain valid; implement only
  what you need and always satisfy the full `OperationHandler` contract.
- Return deterministic, non-empty strings from `conflict_key()` and
  `describe_change()`. Raise `ContractError`/`ValueError` subclasses with
  actionable context for invalid parameters or unsupported decoded targets.
- Test with synthetic fixtures and `MemoryAssetSource`; never commit game
  assets, extracted data, encryption keys, or decompiled scripts.

The built-in compatibility tests cover every optional-capability combination,
version mismatches, incomplete or non-callable adapters, invalid identifiers,
duplicate registration, public runtime protocols, the copyable compatibility
template, installed entry point metadata, and end-to-end build/preflight with
the example plugin.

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
