# Mod author guide

MOON ANCHOR mods are local, declarative JSON packages. A mod package never
contains executable code, and validation, inspection, preview, and build never
run content from the mod.

## Manifest

Format `1.1.0` adds an `operations` array to the `1.0.0` manifest fields:

```json
{
  "format_version": "1.1.0",
  "id": "example-mod",
  "content": ["content/notes.json"],
  "operations": [
    {
      "op": "datatable.set_cell",
      "target": "Record/Content/Example/DT_Example.uasset",
      "params": {"row": "ExampleRow", "property": "Level", "value": 9}
    }
  ]
}
```

`content` still lists 1 to 100 ordered JSON files with `title` and
`description` fields. Operation identifiers must be valid lowercase identifiers,
targets must be safe portable asset paths, and operation parameters must be
plain finite JSON.

Format `1.2.0` adds a `payloads` array to the `1.1.0` fields for opaque
payload files used by `raw.replace_asset`, `raw.asset_pack`, and
`mcpk.replace_entry`. Each
entry contains exactly `path`, `sha256`, and `size`:

```json
{
  "format_version": "1.2.0",
  "id": "raw-replacement-example",
  "content": ["content/notes.json"],
  "payloads": [
    {
      "path": "raw/DT_Example.uasset",
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "size": 1234
    }
  ],
  "operations": [
    {
      "op": "raw.replace_asset",
      "target": "Record/Content/Example/DT_Example.uasset",
      "params": {"files": {"DT_Example.uasset": "raw/DT_Example.uasset"}}
    }
  ]
}
```

`payloads` contains 1 to 32 entries. Payload paths are portable relative paths
resolved inside the manifest directory; traversal, absolute paths, links or
junctions, reserved Windows names, and case-insensitive duplicates are
rejected, as is a payload path that collides with a `content` path or resolves
to the manifest file itself. `sha256` must be lowercase 64-character hex;
`size` must be a nonnegative integer up to 64 MiB per payload and at most
128 MiB total. Manifest validation, `inspect`, and preview check declarations
only; `build` and `preflight` read declared payload files as bounded regular
files and require exact size and SHA-256 matches before applying operations.
Payload bytes are opaque data and are never executed, parsed, or rendered.

## Built-in operations

### `datatable.set_cell`

Edits one scalar DataTable cell in a decoded UE4.27 DataTable bundle.

| Parameter | Required | Meaning |
| --- | --- | --- |
| `row` | yes | Non-empty DataTable row name |
| `property` | yes | Non-empty property name within that row |
| `value` | yes | Typed scalar value |
| `array_index` | no | Nonnegative array index, default `0` |

Supported property types are `IntProperty`, `FloatProperty`, `BoolProperty`,
`StrProperty`, `NameProperty`, `EnumProperty`, and `ByteProperty`. Values are
checked strictly against the decoded property type. Complex properties and
`TextProperty` values are not editable with this operation.

### `datatable.set_text`

Replaces one decoded FText (`TextProperty`) cell. The `row`, `property`, and
optional `array_index` parameters (default `0`) select the cell just like
`datatable.set_cell`. `value` is an object describing the complete new FText
history:

| `history` | Required `value` fields |
| --- | --- |
| `none` | `culture_invariant_string` (string or `null`) |
| `base` | `namespace`, `key`, `source_string` (strings) |
| `string_table` | `table_id` (non-empty string), `key` (string) |
| `raw` | `text` (string) |

An optional unsigned 32-bit `flags` field overrides the FText flags; when
omitted, the existing cell's flags are preserved. Unknown fields, wrong
histories, NUL characters, and invalid flags are rejected. A
`string_table.table_id` must exist in the package's name map.

```json
{
  "op": "datatable.set_text",
  "target": "Record/Content/Example/DT_Example.uasset",
  "params": {
    "row": "ExampleRow",
    "property": "Caption",
    "value": {
      "history": "base",
      "namespace": "ExampleNamespace",
      "key": "ExampleKey",
      "source_string": "Updated source text"
    }
  }
}
```

### `datatable.set_struct`

Replaces one native (non-tagged) struct cell. `value` must be an object with
exactly the fields for the decoded native struct type:

| Struct type | Object fields |
| --- | --- |
| `Vector` | `x`, `y`, `z` |
| `Rotator` | `pitch`, `yaw`, `roll` |
| `Quat` | `x`, `y`, `z`, `w` |
| `LinearColor` | `r`, `g`, `b`, `a` |
| `Color` | `argb` (unsigned 32-bit integer) |

Float components must be finite numbers that fit in 32-bit floats and are
canonicalized to float32. Native structs inside tagged structs are edited
with `datatable.set_struct_field`; tagged structs use that operation as well.

```json
{
  "op": "datatable.set_struct",
  "target": "Record/Content/Example/DT_Example.uasset",
  "params": {
    "row": "ExampleRow",
    "property": "Offset",
    "value": {"x": 4.5, "y": 5.5, "z": 6.5}
  }
}
```

### `datatable.set_struct_field`

Edits one field inside a tagged `DataTableStruct` cell. Its parameters are
`row`, `property`, optional `array_index` (default `0`), a non-empty `path` of
1 to 64 field names, and `value`. Each path segment selects a property with
`array_index` `0` inside the current tagged struct, traversing nested tagged
structs until the final field. Struct fields cannot be added, removed, or
reordered. Missing, ambiguous, or non-struct path segments are rejected.

The final field may be a scalar (using the same typed values as
`datatable.set_cell`), an FText field (using the `datatable.set_text` value
object schema), a native struct field (using the `datatable.set_struct`
value object schema), or an array field (using the `datatable.set_array`
value schema for the whole array, including its soft-object and
object-reference elements). Map fields, scalar object references and soft
object references, and whole tagged structs inside a struct are not editable
with this operation.

```json
{
  "op": "datatable.set_struct_field",
  "target": "Record/Content/Example/DT_Example.uasset",
  "params": {
    "row": "ExampleRow",
    "property": "Tag",
    "path": ["TagName"],
    "value": "ExampleTag"
  }
}
```

### `datatable.set_array`

Replaces one top-level `ArrayProperty` DataTable cell. Parameters are `row`,
`property`, optional `array_index` (default `0`), and `value`, which must be a
JSON array. The whole array is replaced, so its length may grow, shrink, or
become empty. Supported element encodings depend on the decoded array's inner
type:

| Inner type | Element value |
| --- | --- |
| `IntProperty` | Signed 32-bit integer |
| `FloatProperty` | Finite number canonicalized to float32 |
| `BoolProperty` | Boolean |
| `ByteProperty` | Integer from 0 to 255 |
| `EnumProperty`, `NameProperty` | Non-empty string without NUL |
| `StrProperty` | String without NUL |
| `TextProperty` | FText object using the `datatable.set_text` value schema; omitted flags preserve the existing element's flags at that index, or `0` for new positions |
| `SoftObjectProperty` | Object with required non-empty `asset_path` and optional `sub_path` string (default `""`); both without NUL or surrogate code points |
| `ObjectProperty` | Signed 32-bit package-local object index (`0` null, negative imports, positive exports) within the package import/export table range |
| `StructProperty` (native) | Object using the matching `datatable.set_struct` schema |
| `StructProperty` (tagged) | Object keyed by every field name of the element struct, with values using these same scalar/FText/array/reference/tagged-struct rules recursively |

Tagged struct array elements cannot add, remove, or reorder fields. A
non-empty tagged-struct array whose existing elements are all absent cannot
infer its fields and is rejected. Arrays whose inner type is a map or another
array are rejected; their cells stay untouched. Soft-object asset paths and
FName array values (`EnumProperty`/`NameProperty`) must resolve in the
package's existing FName map when encoded (an existing name or canonical
`Name_N` suffix); the codec never adds new names. Object-reference elements
are package-local `FPackageIndex` values validated against the package import
and export tables: `0` is null, negative `-n-1` references import `n`, and
positive `n+1` references export `n`. Arrays of `ObjectProperty` cannot
be copied across packages; FName and soft-object arrays translate names into
the destination package name map when copied.

```json
{
  "op": "datatable.set_array",
  "target": "Record/Content/Example/DT_Example.uasset",
  "params": {
    "row": "ExampleRow",
    "property": "Numbers",
    "value": [4, 5, 6]
  }
}
```

### `datatable.insert_array_element`, `datatable.remove_array_element`, and `datatable.move_array_element`

Edit one `ArrayProperty` cell by inserting, removing, or moving one element
instead of replacing the whole array. Parameters are `row`, `property`,
optional `array_index` (default `0`), and:

| Operation | Required parameters | Meaning |
| --- | --- | --- |
| `datatable.insert_array_element` | `index`, `value` | Insert one element before zero-based `index`; `index == length` appends |
| `datatable.remove_array_element` | `index` | Remove the existing element at `index` |
| `datatable.move_array_element` | `from_index`, `to_index` | Move the element at `from_index` to end at `to_index`; both refer to the original array |

Supported element types and value schemas match `datatable.set_array`:
scalar, FName/reference, FText, native-struct, and tagged-struct arrays,
including the soft-object and object-reference schemas above. New
`TextProperty` elements use default flags `0` unless the value object
supplies `flags`. Tagged-struct inserts need an existing element template;
inserting into an empty tagged-struct array is rejected because fields cannot
be inferred. Indexes must be nonnegative signed 32-bit integers, insert
requires `0 <= index <= length`, remove/move require existing elements, and
out-of-range, `None`, unsupported-inner-type, invalid reference, and
oversized-array edits are rejected. A no-op move (`from_index == to_index`)
leaves the target unchanged. All array-cell operations share the cell-level
conflict location, so two edits to the same array cell in one build conflict
before either is applied.

```json
{
  "op": "datatable.insert_array_element",
  "target": "Record/Content/Example/DT_Example.uasset",
  "params": {
    "row": "ExampleRow",
    "property": "Numbers",
    "index": 1,
    "value": 9
  }
}
```

### `datatable.set_map_entry` and `datatable.remove_map_entry`

Edit one entry in a decoded `MapProperty` DataTable cell whose key and value
types are each supported. Any combination of the following key and value
types is allowed:

| Map element type | Key/value schema |
| --- | --- |
| `BoolProperty` | Boolean |
| `ByteProperty` | Integer from 0 to 255 |
| `FloatProperty` | Finite number canonicalized to float32; integer keys must be exactly representable as float32 and distinct int32 keys keep distinct conflict locations |
| `IntProperty` | Signed 32-bit integer |
| `StrProperty` | String without NUL or surrogate code points |
| `EnumProperty`, `NameProperty` | Non-empty FName display string without NUL or surrogate code points |
| `SoftObjectProperty` | Object with required non-empty `asset_path` and optional `sub_path` string (default `""`); both without NUL or surrogate code points |
| `ObjectProperty` | Signed 32-bit package-local object index (`0` null, negative imports, positive exports) within the package import/export table range |

FName-backed values (`EnumProperty`, `NameProperty`, and soft-object
`asset_path`) resolve only in the package's existing name map (an existing
name or canonical `Name_N` suffix); the codec never adds new names. Numeric
suffixes resolve to the same FName identity (for example `ItemA_2` matches
`ItemA` instance number `3`). Untouched entries keep their original key and
value wire bytes verbatim, including original FName index/number pairs. Maps
with FText, struct, array, or other complex element types stay opaque and are
rejected for editing. Maps containing `ObjectProperty` entries cannot be
copied across packages because object indices are package-local; maps with
FName/soft-object entries translate names into the destination package name
map when copied, and a missing destination name is rejected.

| Operation | Required parameters | Meaning |
| --- | --- | --- |
| `datatable.set_map_entry` | `row`, `property`, `key`, `value` | Update an existing key in place or append a new key; optional `array_index` selects the property instance |
| `datatable.remove_map_entry` | `row`, `property`, `key` | Remove an existing key; optional `array_index` selects the property instance |

Existing entry order is preserved, new keys are appended, and a set whose
value is unchanged is a no-op. Missing or duplicate keys, malformed map
bodies, non-finite floats, missing package names, out-of-range object
indices, and unsupported map types are rejected.

```json
{
  "op": "datatable.set_map_entry",
  "target": "Record/Content/Example/DT_Example.uasset",
  "params": {
    "row": "ExampleRow",
    "property": "Lookup",
    "key": "ExampleKey",
    "value": 7
  }
}
```

### `datatable.add_row`, `datatable.remove_row`, and `datatable.rename_row`

Add, remove, or rename whole DataTable rows.

| Operation | Required parameters | Meaning |
| --- | --- | --- |
| `datatable.add_row` | `row`, `prototype` | Append a new row copied from an existing prototype row |
| `datatable.remove_row` | `row` | Remove one existing row |
| `datatable.rename_row` | `row`, `new_name` | Rename one existing row in place |

`datatable.add_row` appends the new row at the end of the row list and copies
the prototype's decoded properties and wire metadata. Existing rows stay
untouched. Applying later cell, struct, array, or map operations with the new
`row` name customizes the copied values. The new row must not already exist,
the prototype must exist, and the new row name must resolve in the package
FName map when encoded (an existing name, or an existing base name with a
canonical ASCII `Name_N` instance suffix in the signed 32-bit instance range).
The codec does not add new names to the package name map.

`datatable.remove_row` removes the named row while keeping the order, values,
and original wire metadata of every remaining row; removing the last row is
allowed and produces a zero-row table. `datatable.rename_row` keeps the row's
position, properties, and property wire metadata; renaming a row to its
current name is a no-op returning the original value unchanged. Duplicate
destination rows, missing source rows or prototypes, and malformed names
(empty strings, NUL, or surrogate characters) are rejected.

```json
{
  "op": "datatable.add_row",
  "target": "Record/Content/Example/DT_Example.uasset",
  "params": {"row": "ExampleRow2", "prototype": "ExampleRow"}
}
```

### `dataasset.set_property`

Edits one nested property in a cooked UE4.27 property-based data asset
(`.uasset` + `.uexp`, codec `record.dataasset`), such as a
`RecConsumableItemDataAsset` that has no DataTable rows. The target must be a
single-export package whose export serializes a plain tagged property list;
DataTable packages keep using the `datatable.*` operations, and one target
cannot mix codecs in a build.

| Parameter | Required | Meaning |
| --- | --- | --- |
| `path` | yes | Non-empty dot-separated property/field path with optional zero-based array indexes, for example `InFieldUse.InFieldEffects[0].NumericValues[0]` |
| `value` | yes | Replacement value matching the decoded target type |
| `array_index` | no | Nonnegative root property instance index, default `0` |

`path` is 1 to 64 steps. Each field name must be non-empty; each `[n]`
index must be a nonnegative signed 32-bit integer selecting an existing
element. Missing or ambiguous properties, malformed paths, out-of-range array
indexes, and paths that traverse through a scalar, array, map, or native
struct field are rejected. Untouched properties, fields, and array elements
keep their original wire bytes, and an edit equal to the current value is a
no-op that round-trips byte-for-byte.

The final target may be:

- a scalar `IntProperty`, `FloatProperty` (finite, canonicalized to float32),
  `BoolProperty`, `StrProperty`, `NameProperty`, `EnumProperty`, or
  `ByteProperty` (byte or FName-backed enum matching the existing property);
- `TextProperty` using the `datatable.set_text` FText object schema
  (existing flags preserved when omitted);
- `ObjectProperty` as a signed 32-bit package-local object index validated
  against the import/export tables, or `SoftObjectProperty` as an object with
  required `asset_path` and optional `sub_path`;
- a native `StructProperty` using the `datatable.set_struct` object schema,
  or a tagged `StructProperty` object keyed by every existing field name;
- an `ArrayProperty` using the `datatable.set_array` list schema, or one
  existing array element addressed by a trailing `[index]`.

Nested tagged struct fields and tagged struct array elements can be traversed
by field name. FName and soft-object values must resolve in the package's
existing FName map; the codec never adds names. `MapProperty` bodies, nested
arrays, unknown property shapes, and editing through native struct field names
remain unsupported and are rejected.

`dataasset.set_property` uses the conflict location
`property path <canonical path> array_index <array_index>`. Two edits to the
same path on one target conflict before either is applied, even when paths use
different spellings of the same index. Parent and child paths also conflict
when one targets a property, struct, or array and another targets a field or
element inside it; non-overlapping edits to sibling fields or sibling array
elements can be combined and apply in manifest order.

```json
{
  "format_version": "1.1.0",
  "id": "data-asset-property-example",
  "content": ["content/notes.json"],
  "operations": [
    {
      "op": "dataasset.set_property",
      "target": "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uasset",
      "params": {
        "path": "InFieldUse.InFieldEffects[0].NumericValues[0]",
        "value": 50.0
      }
    }
  ]
}
```

### `raw.replace_asset`

Replaces one whole uninterpreted asset bundle with raw bytes from
manifest-declared payloads (manifest format `1.2.0`). Parameters are only
`files`, a JSON object with 1 to 64 entries mapping every bundle file path of
the target asset to a declared payload path:

```json
{
  "op": "raw.replace_asset",
  "target": "Record/Content/Example/DT_Example.uasset",
  "params": {
    "files": {
      "DT_Example.uasset": "raw/DT_Example.uasset",
      "DT_Example.uexp": "raw/DT_Example.uexp"
    }
  }
}
```

The supplied file set must exactly match the target bundle's files: partial
replacement, extra bundle files, renames, additions, and removals are rejected.
Each payload path must be declared in the manifest `payloads` array; missing,
undeclared, size-mismatched, or digest-mismatched payloads fail the build.
Replacement bytes are copied verbatim into a new immutable bundle; replacing
every byte with identical bytes is a no-op returning the original value.
`describe_change` reports the bundle file count, file names, and old and new
total byte sizes.

`raw.replace_asset` uses the `record.raw` opaque codec, which preserves the
bundle file set and bytes without parsing UE assets, names, object indices, or
engine versions. It deliberately bypasses typed structural validation and
cross-package translation: authors must supply bytes compatible with the target
game build, and the framework does not verify asset structure or compatibility.
Raw replacement never merges with typed edits or a second raw replacement on
the same target: the whole asset bundle is one conflict location, and mixing
codecs on one target is rejected as a conflicting codec regardless of operation
order. Operations on different targets remain independent.

### `raw.asset_pack`

Installs an opaque ZIP archive of asset files under one virtual target prefix
from a manifest 1.2.0 declared, size- and SHA-256-verified payload. Entries
are safe relative paths inside the archive; each entry is staged at
`<target>/<entry path>`. This operation can both add new asset packages (such
as cooked material and texture assets) and replace existing assets, so it
allows a single declarative mod to ship a self-contained asset pack. Payload
bytes are never parsed as engine assets or executed.

| Parameter | Required | Meaning |
| --- | --- | --- |
| `payload` | yes | Manifest-declared payload path of the ZIP archive |

```json
{
  "format_version": "1.2.0",
  "id": "asset-pack-example",
  "content": ["content/notes.json"],
  "payloads": [
    {
      "path": "raw/assets.zip",
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
      "size": 1234
    }
  ],
  "operations": [
    {
      "op": "raw.asset_pack",
      "target": "Record/Content/Example",
      "params": {"payload": "raw/assets.zip"}
    }
  ]
}
```

Archive rules:

- entries must be files (safe directory entries are ignored), use forward
  slashes, and pass asset path validation; absolute paths, traversal, control
  characters, reserved Windows names, links, encrypted entries, duplicate or
  case-colliding names, and unsupported compression methods are rejected;
- only stored and deflated ZIP compression are supported; the end record is
  bounded before parsing, and the archive must contain at least one file, at
  most 4,096 entries, at most 64 MiB per entry, and at most 256 MiB total
  uncompressed bytes;
- staged output paths are `<target>/<entry>` and share the normal staged
  case-collision and prefix-collision checks with all other operations.

The target prefix does not need to exist in the vanilla asset source; it can be
an existing directory prefix or a new one, but a path that identifies an
existing asset file is rejected. Staged files are packaged by
patch-pak, bundle, and loose-file install flows exactly like other staged
outputs; Record patch paks still require every staged path to start with
`Record/` and must not target `Record/Content/Paks` or loose `Script.uep`.
Mixing `raw.asset_pack` and single-target operations on the exact same target
string is rejected; overlapping output paths with another operation fail the
duplicate staged path check. The operation uses the `record.raw` codec and is
reported as changed; the framework verifies payload hashes and archive
structure but makes no claim that the contained bytes are compatible with the
game build.

### `mcpk.replace_entry`

Replaces the opaque stored payload of one existing entry inside the
`Record/Content/Script.uep` MCPK container from a manifest 1.2.0 declared,
size- and SHA-256-verified payload. It never parses, decompiles, compiles, or
executes script bytes, and it cannot add, remove, reorder, or edit container
structure, header tags, directory hashes, or name hashes.

| Parameter | Required | Meaning |
| --- | --- | --- |
| `dir_hash` | yes | Unsigned 32-bit directory hash |
| `name_hash` | yes | Unsigned 32-bit file name hash inside that directory |
| `payload` | yes | Manifest-declared payload path with the replacement stored bytes |
| `expected_stored_size` | yes | Unsigned 32-bit stored byte length the existing entry must have |
| `expected_sha256` | no | Lowercase 64-character SHA-256 of the existing stored entry bytes |
| `raw_size` | no | Unsigned 32-bit replacement `raw_size` metadata; omitted preserves the existing value |

```json
{
  "op": "mcpk.replace_entry",
  "target": "Record/Content/Script.uep",
  "params": {
    "dir_hash": 1,
    "name_hash": 257,
    "payload": "raw/script-entry.bin",
    "expected_stored_size": 3,
    "expected_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
    "raw_size": 99
  }
}
```

The target must be exactly `Record/Content/Script.uep` and its bundle must
contain only the single file `Script.uep`. The loose target is excluded from
the default asset source; opt in to it with CLI `--script-archive` on
`build`/`preflight` or `RecordProfile.asset_source(include_script_archive=True)`.
The `(dir_hash, name_hash)` pair must match exactly one existing file record.
Duplicate directory `dir_hash` values or duplicate `name_hash` values within
a directory are rejected, as are missing entries and stale selections whose
current stored size or SHA-256 does not match the declared guards. Typed edits
enforce at most 256 MiB per archive, 4,096 directories, and 65,536 file
records, and reject malformed headers/tables/offsets and over-limit payloads.

Only the selected entry's stored bytes, stored size, and optional `raw_size`
change. Untouched entries keep their payload bytes verbatim; header tags,
hashes, counts, and directory/file ordering are preserved. When the payload
length changes, table offsets are recomputed deterministically. Replacing
bytes with identical bytes (and no `raw_size` change) is a no-op returning the
original value unchanged. The build report shows the entry hashes, affected
entry count (always one), old/new stored sizes, whether `raw_size` changed,
and total archive byte-size change; it makes no script or engine compatibility
claim.

Each edited entry uses conflict location `mcpk entry <dir_hash>:<name_hash>`:
distinct entries may be edited in one manifest in manifest order, while two
operations on the same entry conflict before either is applied. `record.mcpk`
cannot share one target with `record.raw` or any other codec. The loose
staged `Record/Content/Script.uep` output installs through
`install <stage> --apply` as a backed-up loose file; patch-pak packaging
rejects that target. Script/bytecode validity, compression/encryption, and
`raw_size` semantics are outside the framework; a 2026-12-20 user-local
probe confirmed the demo reads the loose file at startup, while valid
payload/script compatibility remains unverified (see
[acceptance-record.md](acceptance-record.md)).

### `locres.replace_string`

Replaces the text of one entry in a UE4 `.locres` localization table.

| Parameter | Required | Meaning |
| --- | --- | --- |
| `namespace` | no | Namespace name; defaults to the empty default namespace |
| `key` | yes | Non-empty key inside the namespace |
| `value` | yes | New string text (empty strings are allowed; NUL is rejected) |

The target entry's key and hashes and unedited entries' string indices and
text stay intact. When the target string table index is unique, its text is
replaced in place. When it is shared by other entries, the new text is stored
in a fresh string-table entry, only the selected entry is repointed to it, and
the original string's `ref_count` is decremented when it matches the number of
referencing entries (otherwise existing metadata is preserved), so unrelated
keys with the same original text are not changed. A missing namespace, missing
key, duplicate key, or invalid model is rejected. A replacement equal to the
current text is a no-op and produces an unchanged target.

### `locres.add_string`

Adds one entry to a version 2 or 3 `.locres` localization table.

| Parameter | Required | Meaning |
| --- | --- | --- |
| `namespace` | no | Namespace name; defaults to the empty default namespace and is created when absent |
| `key` | yes | Non-empty new key inside the namespace |
| `value` | yes | Localized string text (empty strings are allowed; NUL is rejected) |
| `source` | no | Source string whose CRC32 hash is stored as the entry's source hash; defaults to the empty string |
| `source_hash` | no | Explicit unsigned 32-bit source-string hash instead of `source`; `source` and `source_hash` cannot both be given |

The new entry's key and namespace hashes use the file version's optimized
hash algorithm (CRC32 for version 2, folded CityHash64 UTF-16 for version 3).
A fresh string-table row is appended for the new text, so existing string
indices, encodings, and entries stay intact. Duplicate keys within the target
namespace and duplicate namespaces with the same name are rejected; use
`locres.replace_string` to change an existing entry.

### `locres.remove_string`

Removes one entry from a version 2 or 3 `.locres` localization table using
required `key` and optional `namespace` (defaults to the empty namespace).
Missing namespaces or keys, duplicate keys, and out-of-range indices are
rejected. The namespace is kept even when it becomes empty. Unrelated
entries keep their string indices and encodings; the removed entry's
string-table row is retained (so other indices stay stable) and its
`ref_count` is decremented only when it matched the number of referencing
entries.

## Conflicts and determinism

Two operations that edit the same logical location on one target are rejected
before either is applied, even if their JSON parameters differ (for example an
implicit versus explicit default `array_index`, or two values for the same
locale key). Different cells or keys on the same target are allowed. Exact
duplicate operations are also rejected.

`datatable.set_cell`, `datatable.set_text`, `datatable.set_struct`,
`datatable.set_array`, `datatable.insert_array_element`,
`datatable.remove_array_element`, and `datatable.move_array_element` share
the same row/property/array-index edit location, so they conflict with one
another on one cell. `datatable.set_struct_field`
adds its path to that location, allowing different fields of the same tagged
struct to be edited together while rejecting two edits to the same field.
`datatable.set_map_entry` and `datatable.remove_map_entry` add the map key to
the location, allowing different keys of one map to be edited together while
rejecting two edits to the same key. The locres handlers
(`locres.replace_string`, `locres.add_string`, and `locres.remove_string`)
share the namespace/key location, so adding, replacing, and removing the same
entry conflict with one another.

The row lifecycle handlers (`datatable.add_row`, `datatable.remove_row`, and
`datatable.rename_row`) use a row-level conflict location (`row 'Name'`):
`add_row` uses its new row name, while `remove_row` and `rename_row` use their
existing source row name. Two lifecycle operations with the same location
conflict before either is applied (for example renaming and removing the same
source row, or adding and removing a row with the same name). Row names are
resolved in manifest order: later cell operations may edit a row after
`add_row` or `rename_row` introduces its new name, or before `remove_row` or
`rename_row` changes an existing name. Duplicate destinations and missing rows
or prototypes are rejected when operations are applied.

`dataasset.set_property` uses the canonical property path and root
`array_index` as its conflict location. Two edits to the same or overlapping
parent/child paths on one target conflict before either is applied, while
non-overlapping edits to different properties, sibling fields, or sibling
array elements of the same data asset can be combined and applied in manifest
order. DataTable packages and data asset packages use separate codecs
(`record.datatable` and `record.dataasset`).

`raw.replace_asset` uses the whole-target location `raw asset bundle`: two raw
replacements of one target conflict before either is applied, and a raw
replacement cannot share a target with typed DataTable/DataAsset/LocRes
operations because each target accepts only one codec's operations in a
build.

`mcpk.replace_entry` uses the entry location
`mcpk entry <dir_hash>:<name_hash>`. Operations on different entries of one
`Script.uep` may be combined and are applied in manifest order; two edits to
the same entry conflict before either is applied, and `record.mcpk` cannot mix
with other codecs on that target.

Use one operation per edited cell, field, property path, map key, or
localization entry so the build and preflight reports and patch contents
describe every change unambiguously.

## Mod Creator desktop walkthrough

The desktop **Mod Creator** is a beginner-friendly editor for supported
DataTable and DataAsset parameters. It creates the declarative JSON manifest
for you, runs the existing validation and preflight pipeline, and exports a
`.moonmod` bundle. It is intentionally separate from installation: editing,
preflight, and export never modify game files, install a mod, or write into a
game installation.

### Launch

You can open the Mod Creator from either desktop entry point:

- In the mod manager (`python -B -m moonanchor gui` or `moonanchor.exe`),
  choose **Mod Creator...** in the top-right corner.
- Launch it directly with `python -B -m moonanchor creator` (or
  `moonanchor.exe creator`).

The Mod Creator uses Tk, which is included with the official Windows Python
installer. Exporting a `.moonmod` also needs `repak`; the Windows standalone
archive bundles it, or pass `--repak <path>`, set `MOONANCHOR_REPAK`, or put
`repak` on `PATH`.

Keep extracted game assets local and outside the repository. You need a
supported cooked UE4.27 `.uasset` plus its matching `.uexp` file in the same
local folder (for example, an extracted DataTable or a property-based data
asset that the existing codecs can decode and round-trip). Never commit
extracted game content, encryption keys, or build caches.

### Edit a DataTable scalar parameter

1. Choose **Browse...** and select a local `.uasset` file. Its matching
   `.uexp` must sit beside it.
2. Check the **Target path**. When the selected path contains a
   `Record/Content/...` folder chain, that path is filled in automatically;
   otherwise it defaults to `Record/Content/<filename>`. You can edit it to
   the real game path before continuing. Paths must start with `Record/` and
   pass the normal portable asset-path validation.
3. Choose **Add asset**. The tree shows the asset, its rows, and every
   property. Editable scalar cells use type-appropriate controls (integer,
   finite float, boolean checkbox, or text). Unsupported cells stay visible in
   the tree with the reason shown when selected.
4. Select the field in the tree, enter a **New value**, and choose
   **Apply change**. The **Original**, **Current**, and **Status** columns show
   what changed. **Reset selected** restores one field; **Reset all** discards
   every pending edit.

For example, add a synthetic or local DataTable at
`Record/Content/Test/DT_Test.uasset`, select **Row: Alpha** ->
`Level`, change `5` to `9`, and apply it. The manifest preview contains:

```json
{
  "op": "datatable.set_cell",
  "target": "Record/Content/Test/DT_Test.uasset",
  "params": {"row": "Alpha", "property": "Level", "value": 9}
}
```

### Edit a nested DataAsset property (#94 example)

1. Add a local `.uasset` + `.uexp` pair for a property-based data asset,
   such as `Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uasset`. The
   tree shows **Properties** with editable scalar leaves, including nested
   tagged-struct fields and existing array elements.
2. Select `InFieldUse.InFieldEffects[0].NumericValues[0]`. The original
   value is `25.0`.
3. Enter `50` as the new value and choose **Apply change**. The generated
   operation is:

```json
{
  "op": "dataasset.set_property",
  "target": "Record/Content/Record/Data/Item/DA_ITEM_CON_0001.uasset",
  "params": {
    "path": "InFieldUse.InFieldEffects[0].NumericValues[0]",
    "value": 50.0
  }
}
```

Nested scalar, enum, name, boolean, byte, and string leaves inside tagged
structs and existing array elements use the same `dataasset.set_property`
path form. Fields the codec or Mod Creator does not support (for example
`MapProperty`, nested arrays, FText objects, native structs, or soft/object
references) appear as **unsupported** with a clear reason instead of failing
mysteriously; they can still be edited by hand in a manifest with the matching
operation when supported by the codec.

### Add metadata and export

1. Fill in **Mod ID** (lowercase letters, digits, and hyphens, for example
   `my-first-mod`), **Title**, and **Description**. The **Manifest preview**
   tab shows the generated format `1.1.0` manifest and
   `content/notes.json` metadata as you edit.
2. Choose **Validate & preflight**. This runs the existing manifest validation
   and `preflight` pipeline against the edits in memory. The
   **Validation / build report** tab lists each operation as `[changed]` or
   `[unchanged]` with resolved old and new values. Preflight writes no build
   artifacts and changes no game files.
3. Choose **Export .moonmod...** and pick a new output file. Export runs
   validation, preflight, `build`, staging, and the existing `.moonmod`
   bundle writer with `repak`. The report shows the bundle path, SHA-256, and
   size. Existing output files are never overwritten.
4. Verify the result with the existing CLI workflow before sharing or
   installing. A dry run checks the bundle, pak metadata, and hashes without
   writing anything:

```powershell
python -B -m moonanchor install dist\my-first-mod.moonmod --game-root <game-root>
```

Only after reviewing the plan, close the game and use `--apply` (or the mod
manager) when you are ready to install. The Mod Creator itself never installs
the mod.

Invalid values (wrong number format, out-of-range integers/bytes, non-finite
floats, unknown package names, or unsupported fields) and failed validation,
preflight, build, or export steps are shown inline or in the report tab with
the underlying framework error.

### Projects, the Asset Browser, and localization

The creator can save its work as a versioned `.moonproject` file. A project
keeps the mod metadata, selected game profile, local asset references, edits,
and reusable presets, and can be reopened later. **Asset browser...** searches
a folder of extracted assets, an asset catalog, or the configured game
profile; supported `.uasset` and `.locres` entries open directly in the
creator. Localization tables are edited per namespace/key with
`locres.replace_string`.

Missing or changed source assets are reported when a project opens. Their
edits are kept as `stale`, `orphaned`, or `missing-asset` and block export
until reviewed. See [Workbench projects and the Asset Browser](workbench-projects.md)
for the full walkthrough, project format reference, and current limits.

### Current Mod Creator limits

- DataTable editing covers top-level scalar cells
  (`IntProperty`, `FloatProperty`, `BoolProperty`, `StrProperty`,
  `NameProperty`, `EnumProperty`, and byte or enum `ByteProperty`).
  FText, struct, array, map, and reference cells are listed as unsupported in
  this first release.
- DataAsset editing covers scalar leaves through tagged structs and existing
  array elements, including the #94 nested path example. Whole FText objects,
  native structs (Vector/Rotator/Quat/LinearColor/Color), maps, nested arrays,
  object/soft-object references, empty arrays, and adding/removing elements are
  not exposed in the window yet and are listed with reasons.
- Localization editing covers existing `.locres` namespace/key entries
  through `locres.replace_string`. Duplicate or out-of-range entries are
  listed as unsupported, and adding/removing entries remains CLI-only.
- Mod Creator uses the built-in Record codecs and handlers; plugin entry points
  are not loaded by the desktop window. The manifest CLI still supports the
  full documented operation set, including row/array lifecycle and raw/MCPK
  operations.

## Build, package, and install

```powershell
python -B -m moonanchor validate path\to\manifest.json
python -B -m moonanchor preview path\to\manifest.json
python -B -m moonanchor preflight path\to\manifest.json
python -B -m moonanchor build path\to\manifest.json --stage stage\my-mod
python -B -m moonanchor package stage\my-mod --output dist\my-mod.pak --repak <path-to-repak>
python -B -m moonanchor bundle stage\my-mod --manifest path\to\manifest.json --output dist\my-mod.moonmod --repak <path-to-repak>
```

The Windows standalone archive bundles `repak.exe`, so `--repak` can be
omitted there; wheel/source runs resolve `repak` from `--repak`,
`MOONANCHOR_REPAK`, or `PATH`.

`bundle` packages a staged build together with its validated source manifest
and content into a portable `.moonmod` archive. Players install the bundle with
`python -B -m moonanchor install dist\my-mod.moonmod` (dry run) followed by
`--apply`; the installer re-verifies the contained patch pak with `repak` and
uses the usual backup, lock, running-game guard, and uninstall record flow.
Bundles are deterministic stored ZIP archives; treat them as untrusted input,
validate them before sharing, and never include keys or extracted game assets.
Writer and loader enforce these limits: archive at most 256 MiB, pak payload
at most 128 MiB, `bundle.json` at most 4 MiB, source manifest/content JSON at
most 64 KiB each, 1-100 source content files, 1-32 manifest 1.2.0 source
payload files (at most 64 MiB each and 128 MiB total), at most 160 archive
members, and at most 1 MiB central directory (checked before ZIP parsing).
Manifest 1.2.0 bundles additionally store their declared payload files under
`source/payloads/<path>` and verify each against both its bundle metadata and
manifest SHA-256/size pins; old bundle shapes remain readable with no payload
list. Bundles for manifest 1.2.0 are accepted by static catalog build and
verification.

`preflight` runs the same manifest, conflict, asset-source, codec, edit, and
structural checks as `build` without writing build or stage artifacts, then
prints the resolved per-operation changes and target states. Reading uncached
game assets may still populate the configured or default `.cache/record` local
asset cache.
Builds stage deterministic files plus `build.json` and `build-report.txt`.
Both reports list each operation with `[changed]` or `[unchanged]` and its
resolved old and new values, for example:

```text
Operations:
  1. datatable.set_cell -> Record/Content/Test/DT_Test.uasset [changed]
     row 'Alpha' property 'Level' array_index 0: 5 -> 9
  2. datatable.set_struct -> Record/Content/Test/DT_Test.uasset [changed]
     row 'Alpha' property 'Vector' array_index 0: DataTableVector(x=1.0, y=2.0, z=3.0) -> DataTableVector(x=4.0, y=5.0, z=6.0)
  3. datatable.set_struct_field -> Record/Content/Test/DT_Test.uasset [changed]
     row 'Alpha' property 'Tag' array_index 0 path ('TagName',): 'ItemA' -> 'ItemB'
  4. datatable.set_array -> Record/Content/Test/DT_Test.uasset [changed]
     row 'Alpha' property 'Numbers' array_index 0: (1, 2, 3) -> (4, 5, 6)
  5. locres.add_string -> Record/Content/Localization/Game/en/Game.locres [changed]
     namespace '' key 'ExampleKey': None -> 'New text'
```

Packaging and installation are separate steps. `install`, `uninstall`, and
`install-pak` are dry-run by default; review the printed plan before using
`--apply`. Install records and backups live in a state directory outside the
game root. Patch paks are placed only as a new
`Record/Content/Paks/<mod-id>_P.pak` file and are never overwritten.

The loose `Record/Content/Script.uep` target is excluded by default. Pass
`--script-archive` to `build`/`preflight` to opt in to reading the loose
`Script.uep` file as a read-only target. The flag requires the loose file to
exist: without it, ordinary asset builds work unchanged and script-archive
access reports a clear error. Install its staged build with
`install <stage> --apply` (loose file with backup/restore). Patch-pak
packaging rejects the `Script.uep` target because engine pak-override
behavior is unverified and not relied on.

### Bundles and static catalogs

`bundle` produces a portable `.moonmod` archive; install it with
`python -B -m moonanchor install dist\my-mod.moonmod` (dry run) followed by
`--apply`. Pass `--sha256 <digest>` to pin a downloaded bundle's archive hash
before validation and installation.

Authors can publish a static catalog of local `.moonmod` files for discovery
and integrity checks. Catalog format version 2 adds optional display metadata,
supplied with a strict sidecar JSON file keyed by mod id:

```json
{
  "my-mod": {
    "name": "My Mod",
    "description": "Short summary shown by catalog show.",
    "author": "Author Name",
    "version": "1.0.0",
    "homepage": "https://example.test/my-mod",
    "tags": ["story", "quality-of-life"]
  }
}
```

```powershell
python -B -m moonanchor catalog build dist\bundles\*.moonmod --output dist\catalog.json --metadata dist\catalog-metadata.json
python -B -m moonanchor catalog list dist\catalog.json
python -B -m moonanchor catalog show dist\catalog.json my-mod
python -B -m moonanchor catalog verify dist\catalog.json
python -B -m moonanchor catalog verify dist\catalog.json --skip-remote
python -B -m moonanchor catalog install dist\catalog.json my-mod
python -B -m moonanchor catalog install dist\catalog.json my-mod --apply
python -B -m moonanchor catalog page dist\catalog.json --output dist\index.html

# Hosted catalog URLs are explicit opt-in network access
python -B -m moonanchor catalog list https://example.test/mods/catalog.json
python -B -m moonanchor catalog show https://example.test/mods/catalog.json my-mod
python -B -m moonanchor catalog verify https://example.test/mods/catalog.json --download
python -B -m moonanchor catalog download https://example.test/mods/catalog.json my-mod --output my-mod.moonmod
python -B -m moonanchor catalog install https://example.test/mods/catalog.json my-mod --download
```

Bundles listed by `catalog build` must live under the catalog output directory;
their catalog paths are relative paths (or plain `https://` URLs when authoring
a hosted catalog by hand). Entries are sorted by mod id and include the bundle
size/SHA-256, profile, manifest format version, patch-pak metadata, and source
manifest integrity summary. Display metadata is optional; when `--metadata` is
supplied it must cover every bundled mod id and contain no unknown ids.
`display.name` is required (1-120 characters); optional `description`
(max 500), `author` (max 100), `version` (max 32), `homepage` (plain
`https://` URL, max 2048, no credentials or fragment), and `tags` (1-10 unique
strings, max 32 characters each) are validated strictly. Strings reject
control characters and outer whitespace.

Catalog JSON is deterministic, capped at 4 MiB and 1000 entries, and rejects
duplicate keys, unknown fields, unsafe paths, duplicate ids, and unsorted
entries. `catalog build` emits format version 2; version 1 catalogs remain
readable. `catalog list` prints entries (or validated JSON with `--json`),
and `catalog show` displays display metadata, integrity fields, and next-step
commands. `catalog install` verifies the selected local entry's size,
checksum, bundle metadata, and `repak` pak before reusing the normal dry-run
and `--apply` installer. `catalog verify` checks referenced local bundle
files, sizes, checksums, and metadata; it fails on `https://` entries unless
`--skip-remote` is passed (verifies local entries and reports skipped remote
entries) or `--download` is passed (explicitly downloads and verifies remote
entries).

A catalog can also be loaded from a plain `https://...json` URL with
`catalog list`, `show`, `verify`, `download`, or `install`; relative
entry paths resolve against that URL. Network access stays off by default:
remote entries are refused unless `--download` is explicit. `catalog show`
prints the resolved URL, expected size/SHA-256, and ready-to-run download and
install commands for after manual download. `catalog download` fetches one
remote entry to a new `--output` path, verifies HTTPS transport, expected
size and SHA-256, and full bundle metadata before publishing, and never
overwrites an existing file. `catalog verify --download` and
`catalog install --download` use temporary downloaded copies; installs
remain dry-run until `--apply`. A catalog is discovery metadata only, not a
trust grant: installing any downloaded bundle still runs full bundle
validation and `repak` verification. `catalog page` generates a
deterministic, self-contained HTML catalog browser with HTML-escaped display
metadata, resolved download URLs, checksums, and ready-to-run commands; it
never includes scripts, external resources, or local filesystem paths and
never overwrites existing output. See [catalog-hosting.md](catalog-hosting.md)
for a GitHub Pages-compatible static layout.

Never commit encryption keys, extracted game assets, decompiled scripts, or
build caches. Keep local game paths, caches, and package artifacts in
gitignored locations.
