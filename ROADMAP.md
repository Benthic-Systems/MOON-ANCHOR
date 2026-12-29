# MOON ANCHOR roadmap

Status snapshot: 2026-12-29, latest stable release `v1.14.0` (published 2026-12-28). Post-release changes on `main` are merged source, not a new distribution release. The supported
scope remains Fate/EXTRA Record on the documented demo layout
(`docs/compatibility.md`). Items after the next milestone are candidates, not
commitments.

## Next milestone

- **Fate/EXTRA Record full-release validation** (waiting on the full game,
  scheduled for 2027-01-28): when available, re-verify the Record profile,
  asset layouts, codecs, packaging, and install/restore paths against the
  released build. Update tests, `docs/compatibility.md`, and the profile only
  for verified behavior; support remains limited to the documented demo
  layout until validation is complete. This work stays within the existing
  Fate/EXTRA Record scope and follows the release gates in
  `docs/releasing.md` and `SCOPE.md`.

## Modding Workbench

- **Studio preview packaging merged on main after `v1.14.0` (pending release):** The read-only synthetic Spine preview and pinned TWICE runtime are included in merged source packaging checks. Installed-wheel Windows acceptance passed with synthetic inputs, playback, PNG export, and clean shutdown. A non-publishing Release workflow rehearsal and the CI executable smoke test passed on the current main commit. Interactive synthetic acceptance of the exact Windows executable passed (native picker, default browser, playback, PNG capture and clean exit). The Studio packaging changes are not part of published `v1.14.0` artifacts.
- **Workbench Milestone 2 and Project Management V2 shipped in `v1.14.0`:** versioned `.moonproject` projects with local asset references and hash-pinned edits; a searchable Asset Browser over Record catalogs, local folders, and the configured game profile; multi-asset Mod Creator integration; `.locres` localization editing; project undo/redo, presets, conflict surfacing, and project-to-`.moonmod` export. Project Management V2 adds asset-level undo/redo, hash-verified relinking, stale edit review, atomic local crash recovery, and a linked project health summary. Full Character Studio and game-derived asset integration remain future milestones.

## Shipped

- Public download and install roadmap complete through `v1.14.0`:
  stdlib-only wheel/sdist releases, checksummed GitHub Release assets,
  deterministic `.moonmod` bundles, static catalog and hosting support, and
  optional reproducible same-toolchain Windows standalone archives with a
  pinned bundled `repak` and the stable `moonanchor-win64.zip` alias.
- Record profile and modding stack: DataTable, `.locres`, explicit opt-in
  loose `Script.uep` routing, manifest 1.2.0 hash-pinned opaque raw
  whole-asset replacement, and strict container-level `mcpk.replace_entry`
  with conflict/diagnostic reporting. Script/bytecode execution is not
  supported.
- Player tooling: dry-run-first transactional install/uninstall with
  backup/restore, `catalog` workflows, the `v1.10.0` guided terminal menu,
  and the `v1.11.0` desktop mod manager window (`moonanchor gui`; default
  no-argument standalone launch) with optional local-only startup splash
  install/remove, plus the `v1.12.0` verified application self-updates and
  backup-preserving mod updates from a selected `.moonmod` or optional
  static catalog URL, and the `v1.13.0` Mod Creator GUI for supported
  DataTable/DataAsset parameters.
- Live user-local Record acceptance checks recorded in
  `docs/acceptance-record.md`: the title-flow patch override and the
  2026-12-20 loose `Script.uep` startup probe with stock restore. Valid
  `Script.uep` payload/script compatibility remains unverified.
- Offline browser AP planner with bundled demo data; planner-specific ideas
  remain in `tools/ap-planner/ROADMAP.md`, and the project site (landing page,
  guides, Mod Browser) is documented in `tools/website/SITE.md`.

## Optional future work

None of these are committed or scheduled, apart from the full-release
validation above:

- **PyPI trusted publishing:** the gated workflow is implemented but stays
  disabled until `PYPI_AUTHORIZED` and the protected `pypi` environment are
  configured; enabling it would let users install the stdlib-only wheel and
  sdist from PyPI instead of release assets.
- **Further operations and diagnostics:** more typed Record operation handlers
  and clearer conflict diagnostics; valid `Script.uep` payload compatibility
  may be probed cautiously, while script/bytecode parsing/execution (MCPK
  Option C) stays rejected.
- **Plugin API:** further stability work and a broader community beta on top
  of the current plugin beta (entry-point loading, metadata-only discovery,
  CLI listing, explicit CLI loading, and the compatibility kit).
- **Builds:** byte-for-byte reproducible standalone executable builds across
  toolchains; same-toolchain rebuilds are already CI-verified and pinned by
  release checksums.
- **Unreal sample engine acceptance:** the self-owned sample and content
  loader are implemented in `examples/unreal-sample`; compiling and running it
  against a local UE 4.27 installation remains a manual acceptance step.
- **AP Planner:** optional improvements tracked in
  `tools/ap-planner/ROADMAP.md`.

## Out of scope for now

- Fixing demo/game bugs, including the demo's first-arena white-light
  flashbang/rendering glitch reported on the Steam demo discussions
  (save/reload clears it; report it upstream).
- Loading mods at runtime inside the game executable.
- Distributing encryption keys, extracted game content, decompiled scripts, or
  game-derived splash assets.
- Executing arbitrary scripts shipped in a mod package.
- Supporting game builds or engine versions without a profile and tests.
- Automatic or distributed splash installation; the optional splash stays
  local-only with no bundled splash assets.
