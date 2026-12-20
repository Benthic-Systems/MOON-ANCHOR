# Content operation expansion design

This document defines the scope, semantics, and safety rules for the
Milestone 14 operation expansion and its Milestone 21 extension. Additive
operations stay within `API_VERSION = 1` and reuse the existing declarative
operation model, conflict checks, diagnostics, and no-op verification.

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

## Deferred higher-risk operations

The following remain explicitly unsupported until separate format and safety
decisions are approved:

- **Opaque/raw asset replacement:** would allow replacing whole uninterpreted
  assets rather than validated typed cells. Requires a decision on provenance,
  size bounds, cross-package compatibility, conflict keys, and whether raw
  bytes can bypass structural round-trip guarantees.
- **MCPK/`Script.uep` editing:** would alter game-loaded script containers.
  Requires a separate trust and compatibility decision, strict container
  validation, and an explicit answer on whether script/bytecode edits belong in
  the declarative safety model at all.

These deferred items must not be enabled implicitly by accepting unknown
operation names or arbitrary params.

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
- Documentation and compatibility matrices match the implemented operations.
