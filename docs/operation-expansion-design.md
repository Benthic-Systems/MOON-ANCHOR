# Content operation expansion design

This document defines the scope, semantics, and safety rules for the
Milestone 14 operation expansion before implementation. Additive operations
stay within `API_VERSION = 1` and reuse the existing declarative operation
model, conflict checks, diagnostics, and no-op verification.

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
`ByteProperty`, `EnumProperty`, `NameProperty`, `StrProperty`,
`TextProperty` (using the `datatable.set_text` value schema; new elements
default to flags `0` unless the value object supplies flags), native
`StructProperty` values, and tagged `StructProperty` objects keyed by every
field name. Tagged-struct arrays require an existing decoded element template;
inserting into an empty tagged-struct array cannot infer fields and is
rejected. Unsupported inner types (object references, soft object references,
maps, nested arrays) stay rejected and untouched.

### Index and error rules

- Indexes must be nonnegative signed 32-bit integers.
- Insert allows `0 <= index <= length`; remove and move require an existing
  element index. Out-of-range operations are rejected.
- Move with `from_index == to_index` is a no-op that returns the original
  model unchanged.
- Existing length limits (`_MAX_ARRAY_ITEMS`) and declarative nesting limits
  apply; `None` insert values are rejected.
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

## Broader scalar map types

`datatable.set_map_entry` and `datatable.remove_map_entry` previously
supported self-contained scalar `BoolProperty`, `FloatProperty`,
`IntProperty`, and `StrProperty` keys and values. Milestone 14 adds
`ByteProperty` as a self-contained one-byte unsigned scalar for both keys and
values. Byte map keys and values must be integers from 0 to 255 (booleans and
strings rejected); entry order, wire preservation of untouched entries, and
conflict locations follow the existing map rules. FName-backed and
object-reference map element types remain unsupported and opaque.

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
- **FName/object-reference maps and soft/object arrays:** require package FName
  remapping, reference validation, and cross-package safety rules before
  editing.

These deferred items must not be enabled implicitly by accepting unknown
operation names or arbitrary params.

## Acceptance criteria

- New array lifecycle handlers validate schemas, reject unsupported targets
  and out-of-range indexes, preserve untouched elements, and round-trip through
  the DataTable codec.
- Byte map handlers round-trip, preserve untouched wire entries, reject invalid
  byte values, and keep existing conflict behavior.
- Handlers are registered in `record_registry()`, exported from
  `moonanchor.adapters.record`, and covered by build/preflight/conflict tests.
- Documentation and compatibility matrices match the implemented operations.
