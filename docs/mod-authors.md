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
object schema), or a native struct field (using the `datatable.set_struct`
value object schema). Arrays, maps, object references, soft object references,
and whole tagged structs inside a struct are not editable with this operation.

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

## Conflicts and determinism

Two operations that edit the same logical location on one target are rejected
before either is applied, even if their JSON parameters differ (for example an
implicit versus explicit default `array_index`, or two values for the same
locale key). Different cells or keys on the same target are allowed. Exact
duplicate operations are also rejected.

`datatable.set_cell`, `datatable.set_text`, and `datatable.set_struct` share
the same row/property/array-index edit location, so they conflict with one
another on one cell. `datatable.set_struct_field` adds its path to that
location, allowing different fields of the same tagged struct to be edited
together while rejecting two edits to the same field.

Use one operation per edited cell, field, or key so the build and preflight
reports and patch contents describe every change unambiguously.

## Build, package, and install

```powershell
python -B -m moonanchor validate path\to\manifest.json
python -B -m moonanchor preview path\to\manifest.json
python -B -m moonanchor preflight path\to\manifest.json
python -B -m moonanchor build path\to\manifest.json --stage stage\my-mod
python -B -m moonanchor package stage\my-mod --output dist\my-mod.pak --repak <path-to-repak>
```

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
```

Packaging and installation are separate steps. `install`, `uninstall`, and
`install-pak` are dry-run by default; review the printed plan before using
`--apply`. Install records and backups live in a state directory outside the
game root. Patch paks are placed only as a new
`Record/Content/Paks/<mod-id>_P.pak` file and are never overwritten.

Never commit encryption keys, extracted game assets, decompiled scripts, or
build caches. Keep local game paths, caches, and package artifacts in
gitignored locations.
