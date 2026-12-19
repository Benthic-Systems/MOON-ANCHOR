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

Use one operation per edited cell or key so the build and preflight reports
and patch contents describe every change unambiguously.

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
```

Packaging and installation are separate steps. `install`, `uninstall`, and
`install-pak` are dry-run by default; review the printed plan before using
`--apply`. Install records and backups live in a state directory outside the
game root. Patch paks are placed only as a new
`Record/Content/Paks/<mod-id>_P.pak` file and are never overwritten.

Never commit encryption keys, extracted game assets, decompiled scripts, or
build caches. Keep local game paths, caches, and package artifacts in
gitignored locations.
