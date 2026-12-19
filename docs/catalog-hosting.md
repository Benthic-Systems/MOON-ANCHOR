# Hosting static mod catalogs

MOON ANCHOR catalogs are static JSON discovery metadata for `.moonmod`
bundles. They can be hosted on GitHub Pages or any other static HTTPS host;
the CLI never uploads, downloads, or modifies hosted content.

A catalog is not a trust grant. Installing a bundle still runs full bundle
validation and verifies the contained patch pak with `repak`; pass
`--sha256 <digest>` to pin the bundle archive hash before installation.

## Static layout

A GitHub Pages-compatible directory keeps the catalog and its bundle paths
relative:

```text
site/
  catalog/
    catalog.json
    bundles/
      my-mod.moonmod
      other-mod.moonmod
```

`catalog build` writes relative bundle paths such as
`bundles/my-mod.moonmod`. If the catalog is hosted with absolute
`https://` URLs instead, edit each entry's `bundle.path` to a plain
`https://` URL ending in `.moonmod`; the strict loader rejects credentials,
fragments, and non-HTTPS schemes.

## Authoring workflow

Keep authoring inputs and metadata outside the published directory when
possible, and keep bundles out of the MOON ANCHOR repository:

```powershell
python -B -m moonanchor bundle stage\my-mod --manifest manifests\my-mod.json --output build\bundles\my-mod.moonmod
python -B -m moonanchor catalog build build\bundles\*.moonmod --output site\catalog\catalog.json --metadata build\catalog-metadata.json
python -B -m moonanchor catalog verify site\catalog\catalog.json
python -B -m moonanchor catalog list site\catalog\catalog.json
python -B -m moonanchor catalog show site\catalog\catalog.json my-mod
```

The optional `--metadata` sidecar is a strict JSON object keyed by mod id.
When supplied, it must cover every bundled mod and contain no unknown ids:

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

Catalog format version 2 stores the merged `display` object; version 1
catalogs without display metadata remain readable. Catalog output is
deterministic and never overwrites an existing file, so remove or rename an
old catalog before rebuilding.

## Client flows

### Offline local mirror or extracted directory

A player who has a catalog directory with its bundles alongside it can verify
and install directly:

```powershell
python -B -m moonanchor catalog verify C:\mods\catalog\catalog.json
python -B -m moonanchor catalog list C:\mods\catalog\catalog.json
python -B -m moonanchor catalog show C:\mods\catalog\catalog.json my-mod
python -B -m moonanchor catalog install C:\mods\catalog\catalog.json my-mod
python -B -m moonanchor catalog install C:\mods\catalog\catalog.json my-mod --apply
```

`catalog install` verifies the selected local entry's bundle size, checksum,
bundle metadata, and `repak` pak before reusing the normal dry-run and
`--apply` installer. Close the game before `--apply`.

### Hosted catalog with `https://` URLs

The core stays offline and has no downloader:

```powershell
python -B -m moonanchor catalog list C:\mods\catalog.json
python -B -m moonanchor catalog show C:\mods\catalog.json my-mod
python -B -m moonanchor catalog verify C:\mods\catalog.json --skip-remote
```

`catalog show` prints the bundle URL, expected size, expected SHA-256, and a
copy-ready install command. Download the bundle in a browser, verify its
SHA-256 independently, then install the local file with the pinned digest:

```powershell
Get-FileHash -Algorithm SHA256 C:\mods\my-mod.moonmod
python -B -m moonanchor install C:\mods\my-mod.moonmod --sha256 <digest>
python -B -m moonanchor install C:\mods\my-mod.moonmod --sha256 <digest> --apply
```

`catalog verify` fails on `https://` entries by default; `--skip-remote`
verifies local entries and reports how many remote entries were skipped.
`catalog install` refuses remote entries and repeats the manual-download
guidance.

## GitHub Pages notes

- Publish the `site/` directory (or its `catalog/` subdirectory) through a
  static Pages workflow. The repository's existing `pages.yml` publishes the
  AP planner build only; copy catalog files into that Pages artifact or use a
  separate Pages source if you want them on the same site.
- GitHub Pages serves files over HTTPS, which matches the catalog's allowed
  `https://` bundle URLs.
- Do not commit bundles, keys, extracted game assets, or decompiled scripts to
  the MOON ANCHOR repository. Host bundles in a separate static site, release
  assets, or another location allowed by the repository content policy.
- Do not add analytics or external scripts to a hosted catalog page; catalogs
  are static JSON and need no executable content.

## Publishing checklist

- [ ] Build every bundle from a validated manifest and never include keys,
      extracted game assets, or decompiled scripts.
- [ ] Run `catalog build` with `--metadata` and confirm `catalog verify`
      succeeds for all local entries.
- [ ] Spot-check `catalog show` for each entry, especially bundle URLs,
      sizes, and SHA-256 digests.
- [ ] Replace bundle files only with new content and rebuild the catalog;
      never leave an old catalog pointing at changed bundles.
- [ ] Publish bundles and `catalog.json` together, then download from the
      public URL and verify checksums as a player would.
- [ ] Remember that catalogs are untrusted discovery metadata: users should
      install with `--sha256` and review the dry-run plan before `--apply`.
