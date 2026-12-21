# Project site

The static GitHub Pages site is built from this directory by
`build-site.cjs` and published from `main` by
`.github/workflows/pages.yml`. Everything is plain HTML, CSS, fonts, and
images: no server, framework, or external runtime is required.

## Pages

| Output | Source | Purpose |
| --- | --- | --- |
| `index.html` | `landing.html` | Platform landing page: tools, downloads, guides, and status |
| `AP-PLANNER/` | `card-ledger-v2.html`, `card-data.js`, fonts, images | Offline AP card planner |
| `guides/` | `guides/` | Beginner install and mod-making guides |
| `mods/` | `mod-browser.html`, `mod-browser.css` | Optional static catalog browser |

Shared assets stay with the AP Planner sources because the planner references
them relative to its own page: fonts in `tools/ap-planner/fonts/`, the brand
emblem in `tools/ap-planner/logo.svg`, and card icons in
`tools/ap-planner/images/`. The build copies them to the unchanged published
paths (`AP-PLANNER/fonts/`, `AP-PLANNER/images/`, `logo.svg`, and
`favicon.svg`). The social card `og-image.png` is website-owned.

## Build

```powershell
node tools/website/build-site.cjs
node tools/website/build-site.cjs --catalog path\to\catalog.json
node tools/website/build-site.cjs --catalog path\to\catalog.json dist
```

The output defaults to `dist/` at the repository root and is gitignored.
`--with-icons` is still accepted for backward compatibility but ignored:
card icons are always bundled. The build refuses to write into its own source
directory, the repository root, or a symlinked output directory.

## Mod Browser

`mods/index.html` is rendered at build time and is script-free. It
shows either:

- the validated catalog summary and one card per entry (display name,
  description, author, version, tags, optional HTTPS homepage, mod id, bundle
  path, bundle size, manifest format, bundle SHA-256, and pak SHA-256), or
- an empty state when no catalog is supplied.

Catalog input is `--catalog <path>`, or `tools/website/catalog.json`
when that file exists (it is not committed today). The build repeats the strict
schema essentials of the Python catalog loader: exact fields, catalog format 1
or 2, `record.pc` profile, bounded sizes, lowercase SHA-256, safe
relative or HTTPS `.moonmod` bundle paths, unique sorted mod ids, and
validated display metadata. Malformed catalogs fail the build instead of being
published.

The Mod Browser is discovery metadata only. It does not copy bundles into the
site, link bundle downloads, install anything, or grant trust: the desktop
manager and CLI still validate the bundle and verify the patch pak before an
install. The authoritative catalog check remains:

```powershell
python -B -m moonanchor catalog verify path\to\catalog.json
```

See [catalog hosting](../../docs/catalog-hosting.md) for the static layout and
publishing workflow. Rebuild the site after changing a catalog.

## Security and CSP

| Page | Content-Security-Policy |
| --- | --- |
| Landing | `default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; font-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'` |
| AP planner | Restrictive policy allowing only the local data script and inline planner script |
| Guides and Mod Browser | `default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'` |

The only inline script on the landing page forwards the URL fragment to the AP
Planner. Guide and Mod Browser pages have no scripts. All fonts and images are
local, and the build tests reject external resource tags.

## Tests

```powershell
node tools/website/test-site-build.cjs
node tools/ap-planner/test-card-ledger-v2.cjs
node tools/website/visual-regression.cjs
```

`test-site-build.cjs` covers landing metadata and navigation, guide
resources and content, Mod Browser empty/catalog/v1 rendering, catalog rejection
cases, argument parsing, and deterministic output. `visual-regression.cjs`
hashes viewport screenshots at 360/768/1440 for the landing page, planner,
Mod Browser, and both guides. Baselines live in `visual-baselines.json` and
are exact PNG hashes tied to a browser and platform; regenerate them with
`--update` only after reviewing the rendered pages. The check skips cleanly
when no Edge/Chrome is installed (for example in Linux CI).

## Roadmap and ideas

Done:

- Split website sources into `tools/website/` while keeping published URLs
  (`/`, `/AP-PLANNER/`, `/mods/`, `/guides/`) unchanged.
- Platform landing refresh with stable, supported, unvalidated, and unreleased
  status cards.
- Mod Browser with validated catalog rendering and an intentional empty state.
- Asset-pack coverage in the mod-making guide, clearly marked unreleased.
- Cross-navigation between downloads, guides, documentation, the AP Planner,
  and the Mod Browser.
- Visual regression across the landing page, planner, Mod Browser, and both
  guides at 360/768/1440.

Ideas (not committed scope):

- Client-side Mod Browser filtering. This would need a deliberate CSP change
  (or a build-time search index) and a catalog loading strategy.
- Hosting real bundles on a separate static host so catalog bundle paths can
  resolve; bundles stay out of this repository.

## Known limitations

- The Mod Browser renders a catalog only at build time. There is no client-side
  catalog loading, search, or filtering, and no bundle hosting in this
  repository.
- The JavaScript catalog validator does not detect duplicate JSON keys; the
  Python loader remains authoritative.
- The supported, tested game layout is the Fate/EXTRA Record demo. The full
  game (scheduled 2027-01-28) is not validated.
- `raw.asset_pack` is unreleased (main branch, `[Unreleased]` changelog) and
  is marked as unreleased in the mod-making guide.
- Guide screenshots use example paths and may lag the exact desktop UI text.
- Visual baselines are sensitive to browser version and font rendering.
