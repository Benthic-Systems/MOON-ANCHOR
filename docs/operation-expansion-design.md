# Content operation expansion design

This document defines the scope, semantics, and safety rules for the
Milestone 14 operation expansion and its Milestone 21 and 22 extensions.
Additive operations stay within `API_VERSION = 1` and reuse the existing
declarative operation model, conflict checks, diagnostics, and no-op
verification.

## Array element lifecycle operations

Existing `datatable.set_array` replaces a whole `ArrayProperty` cell. The
following operations edit the decoded array in place without replacing
unrelated elements:

| Operation | Required parameters | Meaning |
| --- | --- | --- |
| `datatable.insert_array_element` | `row`, `property`, `index`, `value` | Insert one element before the zero-based `index`; `index == length` appends |
| `datatable.remove_array_element` | `row`, `property`, `index` | Remove the existing element at zero-based `index` |
| `datatable.move_array_element` | `row`, `property`, `from_index`, `to_index` | Move the element at `from_index` so it ends at `to_index`; both indexes refer to the original array and other elements keep relative order |

All three accept optional `array_index` (default `0`) to select the property
instance, matching `datatable.set_array`.

### Element value schemas

Supported inner types and value schemas match `datatable.set_array`:
`IntProperty`, `FloatProperty` (canonicalized to float32), `BoolProperty`,
`ByteProperty`, `EnumProperty`, `NameProperty`, `SoftObjectProperty`
(JSON object with required non-empty `asset_path` and optional `sub_path`
string defaulting to `""`), `ObjectProperty` (signed 32-bit package-local
object index), `StrProperty`, `TextProperty` (using the
`datatable.set_text` value schema; new elements default to flags `0` unless
the value object supplies flags), native `StructProperty` values, and tagged
`StructProperty` objects keyed by every field name. Tagged-struct arrays
require an existing decoded element template; inserting into an empty
tagged-struct array cannot infer fields and is rejected.

Soft-object asset paths and FName array values must resolve in the package's
existing name map (an existing name, or an existing base name with a
canonical ASCII `Name_N` suffix); the codec never adds new name-table
entries. Object-reference array elements use UE4 `FPackageIndex` encoding:
`0` is null, negative values reference imports as `-value - 1`, and
positive values reference exports as `value - 1`. Edited indices must be
signed 32-bit integers and fall inside the package import/export table range.
Unsupported inner types (maps and nested arrays) stay rejected and untouched.

### Index and error rules

- Indexes must be nonnegative signed 32-bit integers.
- Insert allows `0 <= index <= length`; remove and move require an existing
  element index. Out-of-range operations are rejected.
- Move with `from_index == to_index` is a no-op that returns the original
  model unchanged.
- Existing length limits (`_MAX_ARRAY_ITEMS`) and declarative nesting limits
  apply; `None` insert values are rejected.
- Invalid soft-object shapes, missing/non-canonical FName references, and
  out-of-range object indices are rejected when operations are applied.
- `describe_change` reports the affected array index and length transition;
  moved elements report the source and destination indexes.

### Conflict granularity

All array-cell operations (`set_array`, `insert_array_element`,
`remove_array_element`, `move_array_element`) share the existing cell-level
conflict location:

`row '<row>' property '<property>' array_index <array_index>`

This is intentionally conservative: two element edits to the same array in one
build conflict before either is applied, avoiding ordering-dependent index
semantics. Edits to different cells or different `array_index` property
instances remain independent.

## Map element types

`datatable.set_map_entry` and `datatable.remove_map_entry` originally
supported self-contained scalar `BoolProperty`, `FloatProperty`,
`IntProperty`, and `StrProperty` keys and values; `ByteProperty` was added
as a self-contained one-byte unsigned scalar for both keys and values. The
Milestone 21 extension adds FName-backed and package-local object-reference
element types. Any combination of supported key and value types below is
allowed:

| Map element type | Value schema and wire meaning |
| --- | --- |
| `BoolProperty` | Boolean; one byte |
| `ByteProperty` | Unsigned byte 0-255 |
| `FloatProperty` | Finite number canonicalized to float32; integer keys must be exactly representable as float32 |
| `IntProperty` | Signed 32-bit integer |
| `StrProperty` | String without NUL or surrogate code points |
| `NameProperty`, `EnumProperty` | Non-empty FName display string; resolved only against the package's existing name map |
| `SoftObjectProperty` | JSON object with required non-empty `asset_path` and optional `sub_path` (default `""`); encoded as an FName asset path plus FString sub path |
| `ObjectProperty` | Signed 32-bit package-local `FPackageIndex` validated against the package import/export table range |

FName-backed map entries resolve existing names or canonical `Name_N`
suffixes in the package name table when edited; no new names are appended to
the table. Untouched entries keep their original key and value wire bytes
verbatim, including their original FName index/number pairs. Decoded keys are
compared by canonical FName identity (index/number pair) or soft-object
identity (FName identity plus sub path), so aliases and duplicate encodings
cannot create false matches or duplicate-key ambiguity. Map bodies containing
duplicate keys, non-finite floats, malformed entries, name indices outside the
name table, or out-of-range object indices are rejected. FName-backed and
soft-object map edits require a decoded package name map; raw opaque bodies
without decode provenance remain unsupported for those types. FText, struct,
array, and other complex map element types remain opaque and are rejected by
map operations.

### Cross-package safety

- Maps with only self-contained scalar key/value types (`BoolProperty`,
  `ByteProperty`, `FloatProperty`, `IntProperty`, `StrProperty`) copy
  verbatim across packages; raw wire bytes are preserved.
- Maps with FName-backed or soft-object key/value types are translated across
  packages by resolving each FName display name in the destination package's
  existing name map. A missing destination name is rejected; no name-table
  entries are added.
- Maps containing `ObjectProperty` keys or values are rejected for
  cross-package copies because object indices are package-local. Arrays of
  `ObjectProperty` are rejected across packages for the same reason.
- Soft-object and FName/Enum arrays are translated across packages by
  re-encoding their decoded elements against the destination package name map;
  missing destination names are rejected.
- Maps with unsupported element types remain opaque and are rejected for
  cross-package copies; maps nested inside copied tagged structs follow the
  same per-property rules.

## Opaque/raw asset replacement

Manifest format `1.2.0` adds top-level `payloads` declarations to the
`1.1.0` fields for opaque whole-asset replacement. Each entry contains exactly
`path`, `sha256`, and `size`:

- 1 to 32 payload entries with unique case-insensitive relative portable paths;
  payload paths use the asset-path rules, must stay inside the manifest
  directory, and reject traversal, links/junctions, and collision with
  manifest `content` paths.
- `sha256` is a lowercase 64-character hex digest; `size` is a nonnegative
  integer up to 64 MiB per payload with at most 128 MiB declared in total.
- Manifest validation, `inspect`, and preview parse declarations only. Build
  and preflight read every declared payload as a bounded regular file and
  require exact declared size and SHA-256 before applying any operation.
  Payload paths must not resolve to the manifest file itself, and missing,
  oversized, or digest-mismatched payload files fail closed.

The `raw.replace_asset` operation replaces one whole asset bundle:

| Parameter | Required | Meaning |
| --- | --- | --- |
| `files` | yes | JSON object mapping every bundle file path of the target to a manifest-declared payload path |

`files` has 1 to 64 entries with portable relative file paths and
case-insensitive uniqueness. The supplied file set must exactly match the
decoded source bundle's file set; partial replacements, extra files, renames,
and additions/removals are rejected. Replacement bytes are opaque and are never
parsed, executed, or rendered; `raw.replace_asset` copies the verified bytes
verbatim for every bundle file. A replacement identical to every source byte
is a no-op returning the original value.

`RawAssetCodec` (`record.raw`) is an intentionally uninterpreted codec: it
decodes an asset bundle into the same immutable `AssetBundle` file map and
encodes only when the file set is unchanged, preserving every byte. The build
pipeline still requires the codec no-op round trip on the source bundle,
preserves the file set, verifies deterministic output hashes/sizes, and checks
structural equality after re-decoding (which for this codec compares the
opaque file map and bytes). It deliberately does not check UE asset structure,
version, compression, or semantic validity: raw bytes bypass typed structural
validation, engine-version checks, and name/object-table validation while still
obeying bundle file-set preservation, declared payload provenance, size caps,
conflict checks, and byte-exact round-trip invariants. Authors are responsible
for supplying bytes compatible with the target game build and package.

### Raw replacement conflicts and cross-package behavior

- `raw.replace_asset` uses the conflict location `raw asset bundle` for its
  whole target, so two raw replacement operations on one target conflict before
  either is applied.
- The target may carry only one codec's operations in a build: mixing
  `raw.replace_asset` with typed DataTable/LocRes operations on the same target
  is rejected as a conflicting codec, regardless of manifest order. Edits to
  different targets remain independent.
- Raw replacement is single-asset and package-scoped: the entire bundle is
  replaced verbatim, with no cross-package name translation, object-index
  translation, merging, or structural compatibility guarantee. The same
  replacement bytes can be reused by authors only when the declared bundle file
  set matches and the target engine/build format is compatible; the framework
  does not verify that compatibility.
- `describe_change` reports the bundle file count, sorted file names, and old
  and new total byte sizes, for example
  `asset bundle 2 file(s) (DT_Test.uasset, DT_Test.uexp): 18 -> 30 bytes`.

### Multi-file opaque asset packs

`raw.asset_pack` installs an opaque ZIP archive beneath one virtual target
prefix from a manifest 1.2.0 declared, size- and SHA-256-pinned payload:

| Parameter | Required | Meaning |
| --- | --- | --- |
| `payload` | yes | Manifest-declared payload path of the ZIP archive |

Archive entries are safe relative paths and are staged at
`<target>/<entry>`; the target does not need to exist in the asset source, so
one operation can add new asset packages and replace existing files. The
handler rejects traversal, absolute paths, control characters, reserved
Windows names, links, encrypted entries, duplicate or case-colliding names,
and compression methods other than stored/deflated, and enforces end-record,
4,096-entry, 64 MiB per-entry, and 256 MiB total uncompressed bounds. The
returned mapping is validated again by the build pipeline (safe paths, byte
values, case collisions, and global staged file/directory collisions), so
overlapping outputs with any other operation fail deterministically. Payload
bytes are never parsed, executed, or rendered; as with `raw.replace_asset`,
the framework makes no UE asset, engine-version, or in-game compatibility
claim.

`RawAssetPackHandler` uses the conflict location `asset pack` for its whole
target and cannot mix with single-target operations on the exact same target.

### Payload-aware handlers

`OperationPayloadHandler` is an optional additive handler capability:
`apply_with_payloads(value, operation, payloads)` receives a read-only mapping
of manifest-declared payload paths to their verified bytes. Build and preflight
call it instead of `apply()` when present; handlers without it remain valid
`OperationHandler` adapters. The built-in `RawReplaceAssetHandler` requires
this capability and rejects direct `apply()` calls without manifest payloads.
The rest of the `OperationHandler` contract (including `validate()`) is
unchanged; `RawReplaceAssetHandler` also implements conflict-location and
change-description hooks. `OperationAssetPackHandler` is the corresponding
optional capability for multi-file outputs: `apply_asset_pack(operation,
payloads)` receives the same verified mapping and returns target-relative
paths to output bytes instead of one edited value; `RawAssetPackHandler`
implements it and rejects direct `apply()` calls without manifest payloads.

## MCPK/script editing trust decision

`Script.uep` edits require a separate trust and compatibility decision,
strict container validation, and an explicit answer on whether script/bytecode
edits belong in the declarative safety model. That decision is recorded in
[mcpk-script-editing-decision.md](mcpk-script-editing-decision.md): Option B
(container-level opaque entry replacement) was approved by the project owner on
2026-12-19 and implemented as `mcpk.replace_entry` (codec `record.mcpk`)
with strict bounds, duplicate-identifier rejection, stale-selection guards,
manifest-verified opaque payloads, entry-level conflicts, and no script
parsing or execution. Script/bytecode-level editing (Option C) remains
rejected and out of scope. No other higher-risk operation is currently deferred
here.

Deferred or rejected items must never be enabled implicitly by accepting
unknown operation names or arbitrary params.

## Acceptance criteria

- New array lifecycle handlers validate schemas, reject unsupported targets
  and out-of-range indexes, preserve untouched elements, and round-trip through
  the DataTable codec, including soft-object and object-reference elements.
- Map handlers round-trip for scalar, FName-backed, soft-object, and
  object-reference key/value types; preserve untouched entries' wire bytes;
  reject invalid values, missing names, out-of-range object indices,
  duplicate/malformed bodies, and unsupported map types; and keep existing
  conflict behavior.
- Cross-package copies translate FName/soft-object references using the
  destination name map, reject missing names, reject package-local object
  references, and preserve self-contained scalar map bytes.
- Handlers are registered in `record_registry()`, exported from
  `moonanchor.adapters.record`, and covered by build/preflight/conflict tests.
- Manifest 1.2.0 payload declarations enforce safe relative paths,
  case-insensitive uniqueness, content-path exclusion, lowercase SHA-256
  digests, per-payload and total size bounds, and bounded regular-file loads
  with exact size/digest verification; payload paths cannot escape the manifest
  directory, traverse links/junctions, or reference the manifest itself.
- `raw.replace_asset` round-trips opaque multi-file and single-file bundles,
  rejects partial/extra bundle mappings, missing or undeclared payloads,
  malformed schemas, identical-replacement no-ops, codec mixing, duplicate raw
  operations on one target, and reports deterministic size-change diagnostics.
- `mcpk.replace_entry` replaces exactly one opaque stored MCPK entry in the
  single-file `Script.uep` target from a manifest 1.2.0 verified payload;
  rejects missing/ambiguous duplicates, stale `expected_stored_size` or
  `expected_sha256` selections, archive/directory/file bounds violations,
  malformed containers, unsupported bundle shapes, and over-limit payloads;
  preserves untouched payloads and layout (recomputing offsets deterministically
  on size change); reports entry hashes, affected entry count, old/new stored
  sizes, `raw_size` change state, and archive size delta; and conflicts per
  entry location and across codecs without parsing or executing script bytes.
- Bundles with manifest 1.2.0 include and verify source payload members against
  manifest and metadata pins; old manifest/bundle payload-free shapes remain
  readable, and catalog verification accepts 1.2.0 bundles.
- Documentation and compatibility matrices match the implemented operations.
