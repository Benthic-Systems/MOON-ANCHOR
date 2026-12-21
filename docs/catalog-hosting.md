# Hosting static mod catalogs

MOON ANCHOR catalogs are static JSON discovery metadata for `.moonmod`
bundles. They can be hosted on GitHub Pages or any other static HTTPS host.
The CLI never uploads or modifies hosted content, and it stays offline by
default: network access happens only when you explicitly pass an
`https://...json` catalog URL or use `--download`.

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
    index.html
    bundles/
      my-mod.moonmod
      other-mod.moonmod
```

`catalog build` writes relative bundle paths such as
`bundles/my-mod.moonmod`. When a player loads the catalog from
`https://<host>/catalog/catalog.json`, relative entries resolve against that
catalog URL (for example
`https://<host>/catalog/bundles/my-mod.moonmod`). If the catalog is hosted
with absolute `https://` URLs instead, edit each entry's `bundle.path` to a
plain `https://` URL ending in `.moonmod`; the strict loader rejects
credentials, fragments, unsafe characters, and non-HTTPS schemes.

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

## Generated static catalog page

Generate a script-free browser page from a local or hosted catalog JSON:

```powershell
python -B -m moonanchor catalog page site\catalog\catalog.json --output site\catalog\index.html
python -B -m moonanchor catalog page site\catalog\catalog.json --output site\catalog\index.html --title "My Mods"
python -B -m moonanchor catalog page https://example.test/mods/catalog/catalog.json --output site\catalog\index.html
```

The page is deterministic, self-contained static HTML with inline CSS only:
no scripts, tracking, external resources, or local filesystem paths. Display
metadata, URLs, identifiers, and checksums are HTML-escaped, and the page
includes a restrictive `Content-Security-Policy` meta tag. It shows the
profile, entry count, catalog format version, each entry's display metadata
and tags, bundle link (relative path for local entries or resolved HTTPS URL
for a hosted catalog), size/SHA-256/pak metadata, and ready-to-run commands.
Commands reference the hosted catalog URL when the catalog was loaded from
HTTPS, or `catalog.json` for a local catalog; put the generated page beside
`catalog.json` so relative bundle links and commands work. `catalog page`
with an HTTPS catalog URL reads only the catalog JSON and never downloads
bundles. Existing output files are never overwritten.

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

### Hosted catalog with `https://` catalog URLs

Point the CLI at the hosted catalog URL. Listing and showing only read the
catalog JSON; bundle downloads require an explicit `--download`:

```powershell
python -B -m moonanchor catalog list https://example.test/mods/catalog/catalog.json
python -B -m moonanchor catalog show https://example.test/mods/catalog/catalog.json my-mod
python -B -m moonanchor catalog verify https://example.test/mods/catalog/catalog.json --skip-remote
python -B -m moonanchor catalog verify https://example.test/mods/catalog/catalog.json --download
python -B -m moonanchor catalog download https://example.test/mods/catalog/catalog.json my-mod --output C:\mods\my-mod.moonmod
python -B -m moonanchor catalog install https://example.test/mods/catalog/catalog.json my-mod --download
python -B -m moonanchor catalog install https://example.test/mods/catalog/catalog.json my-mod --download --apply
```

Local catalog files may also list absolute `https://` bundle URLs and use the
same `--download` flows. Relative entries in a local catalog stay local unless
they are verified or installed as local files.

### What downloads verify

- Only plain `https://` URLs are accepted; TLS certificates are verified with
  the platform trust store, redirects must stay `https://`, and URLs cannot
  contain credentials, fragments, whitespace, or unsafe characters.
- Catalog JSON is capped at 4 MiB; downloads honor the catalog entry's
  expected size (at most 256 MiB), reject unsupported `Content-Encoding` or
  invalid/oversized `Content-Length`, and enforce the exact size and SHA-256.
- Before publishing the downloaded file, the CLI runs full `.moonmod` bundle
  validation and checks that bundle metadata matches the catalog entry.
- `catalog download --output` writes a new file and refuses to overwrite an
  existing path; partial downloads are cleaned up on failure.
- `catalog verify --download` and `catalog install --download` download into a
  temporary directory that is removed after the command. `--skip-remote` and
  `--download` cannot be combined on `catalog verify`.
- `catalog install --download` still prints the dry-run plan unless `--apply`
  is passed, and applying still refuses while the game is running.

Without `--download`, remote entries are refused by `catalog verify` and
`catalog install`. `catalog show` prints the resolved download URL, expected
size/SHA-256, and ready-to-run download/install commands. For a manual
download, verify the file with `Get-FileHash -Algorithm SHA256` and install it
with the pinned digest:

```powershell
python -B -m moonanchor install C:\mods\my-mod.moonmod --sha256 <digest>
python -B -m moonanchor install C:\mods\my-mod.moonmod --sha256 <digest> --apply
```

`catalog verify --skip-remote` still verifies local entries and reports how
many remote entries were skipped.

## GitHub Pages notes

- Publish the `site/` directory (or its `catalog/` subdirectory) through a
  static Pages workflow. The repository's existing `pages.yml` publishes the
  static site build from `tools/website`; copy catalog files into that Pages
  artifact or use a separate Pages source if you want them on the same site.
- The project site's Mod Browser can render a catalog at build time:
  `node tools/website/build-site.cjs --catalog path\to\catalog.json`.
  It validates the catalog metadata and shows display names, versions, tags,
  sizes, and SHA-256 fingerprints, but it never copies or downloads bundles.
  See `tools/website/SITE.md` for details and limitations.
- GitHub Pages serves files over HTTPS, which matches the catalog's allowed
  `https://` catalog and bundle URLs.
- Do not commit bundles, keys, extracted game assets, or decompiled scripts to
  the MOON ANCHOR repository. Host bundles in a separate static site, release
  assets, or another location allowed by the repository content policy.
- Generated `catalog page` HTML contains no scripts, analytics, or
  external resources; keep it that way if you customize the output.

## Publishing checklist

- [ ] Build every bundle from a validated manifest and never include keys,
      extracted game assets, or decompiled scripts.
- [ ] Run `catalog build` with `--metadata` and confirm `catalog verify`
      succeeds for all local entries.
- [ ] Spot-check `catalog show` for each entry, especially bundle URLs,
      sizes, and SHA-256 digests.
- [ ] Replace bundle files only with new content and rebuild the catalog;
      never leave an old catalog pointing at changed bundles.
- [ ] Optionally generate `catalog page <catalog> --output <dir>\index.html`
      for a static browser page, then open it locally and check entries,
      relative bundle links, checksums, and commands.
- [ ] Publish bundles and `catalog.json` together, then verify the hosted
      catalog from the public URL with `catalog list`, `catalog verify
      --download`, and `catalog show` as a player would.
- [ ] Remember that catalogs are untrusted discovery metadata: users should
      review the dry-run plan before `--apply`, and downloads are verified
      against the catalog's size and SHA-256 plus full bundle validation.
