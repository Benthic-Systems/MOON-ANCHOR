# Workbench projects and the Asset Browser

Status: **Milestone 2 of the Modding Workbench vision is implemented** by the
versioned project format, the searchable Asset Browser, multi-asset Mod Creator
integration, localization editing, project undo/redo, presets, conflict
surfacing, and project-to-`.moonmod` export described here. Character Studio
and TWICE integration remain outside this milestone. The project format is
local authoring data, not a distributed mod format; installation stays a
separate action.

## Walkthrough

1. Launch the desktop editor with `python -B -m moonanchor creator` (or
   `moonanchor.exe creator`), or choose **Mod Creator...** in the mod manager.
2. Fill in **Mod ID**, **Title**, and **Description**. Use **New project**,
   **Open...**, **Save**, and **Save As...** in the project bar to manage
   `.moonproject` files.
3. Add an asset:
   - **Browse...** selects a local `.uasset` (with its `.uexp` beside it) or
     a `.locres` file.
   - **Asset browser...** searches a folder of extracted assets or an asset
     catalog. Select an entry and choose **Open in Mod Creator**.
   - A `.uasset` opens as a DataTable or DataAsset; a `.locres` opens as a
     localization table.
4. Select a field in the parameter tree. The original and current values are
   shown together. Edit the value and choose **Apply change**. Unsupported
   fields stay visible with the reason they cannot be edited.
5. Use **Reset selected** or **Reset all** to discard edits, **Undo**/**Redo**
   for project history, and **Save preset...**/**Apply preset** to reuse a
   value for the same operation type.
6. Choose **Run preflight** to validate the project against its local assets.
   Conflicts and unsupported edits are reported before export.
7. Choose **Export .moonmod...** to run the existing deterministic build,
   stage, package, and bundle pipeline. Exporting never installs the mod or
   writes to the game installation.

## Project format reference

A project is a UTF-8 JSON document with the suffix `.moonproject`. Format
version `1.0.0` is the only supported version in this build.

```json
{
  "format_version": "1.0.0",
  "profile": "record.pc",
  "mod": {
    "id": "example-mod",
    "title": "Example Mod",
    "description": "Edits made in the Workbench."
  },
  "assets": [
    {
      "target": "Record/Content/Test/DT_Test.uasset",
      "kind": "datatable",
      "codec_id": "record.datatable",
      "display_name": "DataTable (FTestRow, 2 row(s))",
      "source": {
        "type": "file",
        "path": "assets/Record/Content/Test/DT_Test.uasset"
      },
      "files": {
        "DT_Test.uasset": "<64-character lowercase sha256>",
        "DT_Test.uexp": "<64-character lowercase sha256>"
      }
    }
  ],
  "edits": [
    {
      "asset": "Record/Content/Test/DT_Test.uasset",
      "op": "datatable.set_cell",
      "group": "Alpha",
      "path": "Level",
      "array_index": 0,
      "display_path": "Alpha.Level",
      "type_label": "IntProperty",
      "control": "int",
      "original": 5,
      "value": 9,
      "params": {
        "row": "Alpha",
        "property": "Level",
        "value": 9
      },
      "provenance": {
        "editor": "mod-creator",
        "asset_digest": "<sha256 of the pinned asset files>"
      }
    }
  ],
  "presets": [
    {
      "name": "High level",
      "op": "datatable.set_cell",
      "value": 99,
      "type_label": "IntProperty"
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `format_version` | Exact project schema version. Unsupported versions are rejected with a clear error; no migration is performed yet. |
| `profile` | Selected game profile identifier, for example `record.pc`. |
| `mod` | Mod metadata: `id`, `title`, and `description` strings. |
| `assets` | Ordered local asset references. Each entry records the Record target path, decoded kind, codec, display name, source, and per-file SHA-256 pins. |
| `edits` | Ordered declarative edits with their field identity, original and edited values, generated operation parameters, and provenance. |
| `presets` | Optional named values that can be applied to fields using the same operation. |

### Asset sources

- `{"type": "file", "path": "..."}` reads a local `.uasset` plus its
  `.uexp` companion, or a local `.locres` file.
- `{"type": "cache", "cache_root": "...", "asset_path": "..."}` reads the
  bundle from the local `AssetCache` used by the Record profile. Extracted
  game content stays in that local cache.

Relative paths resolve against the project file's directory. Project files
store references and SHA-256 pins, never base game asset bytes. Keep asset
files and caches out of anything you distribute.

Asset targets are compared case-insensitively. Re-adding an asset for an
existing target (including a `changed` asset that is already loaded) replaces
its source reference in place and preserves its edits. If the new bytes differ
from the version an edit was saved against, the edit becomes `stale` and must
be reviewed before export; restoring the original bytes re-activates it. A
replacement that fails to load leaves the previous asset and its edits
untouched.

### Validation and limits

- Maximum project file size: 8 MiB.
- Maximum 256 assets, 4096 edits, and 128 presets.
- Unknown top-level or entry fields, duplicate JSON keys, invalid targets,
  mismatched codecs, malformed paths, non-finite numbers, and invalid SHA-256
  values are rejected.
- The project file itself must be a regular file, not a symbolic link.
- Metadata, edit, and preset text is bounded; metadata is additionally
  validated by the manifest pipeline before export.

### Opening a project

Each referenced asset is reloaded and its file hashes are checked. Asset
states are:

| State | Meaning |
| --- | --- |
| `loaded` | The source is readable and matches the saved hashes. |
| `changed` | The source is readable but its files differ from the saved hashes. |
| `missing` | The source cannot be read or decoded. |

Edits are bound back to fields by a stable identity (asset target, operation,
group, path, and array index). Edit states are:

| State | Meaning |
| --- | --- |
| `active` | Bound to the current field and applied to the editor session. |
| `stale` | The asset or original value changed; the edit is kept but not applied until reviewed. |
| `orphaned` | The saved field no longer exists in the asset. |
| `missing-asset` | The asset could not be loaded. |
| `invalid` | The saved value or parameters no longer validate against the asset. |

Non-active edits are never silently discarded, and they block export until
they are removed or resolved. Re-adding an asset after fixing its source
re-binds matching edits. An edit whose provenance has no saved
`asset_digest` stays `stale` across save/reopen until it is reviewed, so a
missing digest cannot silently reactivate after a source replacement.

## Asset Browser

The browser classifies every catalog path by the capabilities this build
actually exposes:

| Asset | Type | Capabilities | Status |
| --- | --- | --- | --- |
| `.uasset` | `unreal` | `parameters` | Supported; opens as DataTable or DataAsset. |
| `.locres` | `localization` | `localization` | Supported; opens as a localization table. |
| `.uexp` | `companion` | none | Unsupported alone; open the `.uasset`. |
| `Script.uep` / `.uep` | `script` | none | Script archive editing is not supported. |
| `.pak` | `pak` | none | Installation input, not an editable asset. |
| Other | `other` | none | Reported as unsupported with its extension. |

Search matches asset names and full paths. Results can be filtered by asset
type, capability, and supported-only status. The desktop browser can load:

- a local folder of extracted assets (the folder is catalogued and read in
  place);
- an asset catalog file (list/search works; opening needs an asset source);
- the configured game profile (`MOONANCHOR_RECORD_DIR`, optional
  `MOONANCHOR_RECORD_PAK_KEY`, `MOONANCHOR_REPAK`, and
  `MOONANCHOR_RECORD_CATALOG`), which uses the existing `RecordProfile`
  catalog and `CatalogAssetSource` cache.

## Localization editing

`.locres` files are editable in the Mod Creator. Each unique
namespace/key entry becomes one text field, edited with
`locres.replace_string`. Duplicate namespace/key entries and entries that
reference out-of-range string indexes are shown as unsupported. Adding or
removing localization entries remains available through the manifest CLI
(`locres.add_string` and `locres.remove_string`), not the Workbench editor.

## Multi-asset editing, conflicts, and export

One project can hold edits across many assets and asset kinds. Edits keep
their original value, current value, and operation provenance. Before export
the project checks:

- every edit is `active`;
- no two operations duplicate the same location or share a handler conflict
  key;
- the existing manifest validation, preflight, codec round-trip, and build
  checks pass.

Export generates a format `1.1.0` declarative manifest and content metadata and
runs the same build, stage, patch-pak, and `.moonmod` bundle pipeline used by
the CLI. Installation is a separate command.

## Undo, redo, and presets

Project history stores up to 100 snapshots of metadata, edits, and presets.
Undo and redo restore those snapshots and re-bind edits to the loaded assets.
Adding or removing an asset resets history because the asset set is not part
of a snapshot. Presets store a value for one operation type and can only be
applied to a field with the same operation.

## CLI

```powershell
python -B -m moonanchor project validate path\to\project.moonproject
python -B -m moonanchor project assets path\to\project.moonproject
python -B -m moonanchor project export path\to\project.moonproject --output dist\my-mod.moonmod --repak path\to\repak.exe
```

`validate` reports asset states and unresolved edit issues; `assets` lists
referenced inputs; `export` requires a `repak` backend like any other bundle
build.

## Current limits

- Character Studio and TWICE integration are not part of this milestone.
- The Workbench editor still supports DataTable scalar cells, DataAsset
  scalar leaves through tagged structs and existing array elements, and
  localization strings. FText cells, native structs, maps, nested arrays,
  references, empty arrays, and adding or removing rows/array elements remain
  manifest-CLI workflows.
- The Asset Browser lists catalog entries but cannot open them without a
  configured local asset source. There is no 3D/audio/thumbnail preview.
- Project import from other tools and project schema migration are not
  implemented; an unsupported `format_version` is rejected with a clear
  message.
- Asset sources are not relocated automatically. If a path moves, re-add the
  asset from the browser or edit the project's source path.
- Adding or removing assets is not undoable; edit, metadata, and preset
  changes are.
- A cache-sourced project depends on the local asset cache still containing
  the referenced bundle; missing entries are reported, not re-downloaded
  silently.
