# MOON ANCHOR Modding Workbench vision

## Direction

Evolve MOON ANCHOR into a local-first workbench where modders can browse game
data, edit supported parameters, preview changes, and build shareable mods.
The desktop mod manager and declarative build pipeline provide the starting
point. Character Studio and TWICE can eventually bring animation preview into
the same project workflow.

This is a product vision. It does not change the current release scope or
authorize implementation, public deployment, or changes to TWICE.

## Inspiration

[FFR Modding Tools](https://www.nexusmods.com/finalfantasyresonance/mods/1?tab=description)
combines mod management with specialized editors. Its author describes a Data
tab for tables, a Properties tab for nested values, and a Build workflow that
packages project edits together. It also offers tools for characters, sprites,
models, audio, and other content.

The goal is a similarly approachable workflow for MOON ANCHOR, with original
interfaces and a modular architecture that can grow beyond parameter editing.
The FFR feature descriptions inform the direction. They do not establish how
its internal implementation works.

## Intended experience

1. Open or create a local project and choose a supported game profile.
2. Find an asset in a searchable browser and inspect its supported values.
3. Edit values with controls suited to their types. Review changes against the
   originals and reset them when needed.
4. Preview supported content in the relevant editor, including Character
   Studio when a compatible character is available.
5. Validate the project and build a `.moonmod` bundle. Installation remains an
   explicit, separate action with the existing review and backup workflow.

## Proposed components

| Component | Responsibility |
|---|---|
| Mod Creator | Edit supported DataTable and DataAsset values, review changes, and export declarative mods. |
| Asset Browser | Search supported local assets and open them in the appropriate editor. Show unsupported formats clearly. |
| Project Manager | Save and reopen edits, metadata, and references to local inputs. Coordinate multiple editors through a versioned project format. |
| Character Studio | Preview characters, poses, expressions, skins, and timelines. Offer capture and supported editing workflows as they become available. |
| TWICE | Provide reusable skeleton, pose, and rendering functionality. Keep game-specific discovery and editing in MOON ANCHOR. |
| Mod Manager | Install, update, enable or remove supported mods using the existing safety and restore mechanisms. |

The project format and editor interfaces remain design decisions. Each editor
should use the existing validation and build paths where applicable, and
declare which changes it can actually export.

## Milestones

### 1. Parameter editing

Start with [issue #97](https://github.com/Benthic-Systems/MOON-ANCHOR/issues/97).
Add a Mod Creator to the desktop GUI using the existing codecs and operations.
The first usable path should cover a DataTable scalar edit and the nested
DataAsset property requested in
[#94](https://github.com/Benthic-Systems/MOON-ANCHOR/issues/94), then validate and
export a `.moonmod` bundle. Editing and export leave game files untouched.

### 2. Shared projects and asset discovery

Design a versioned local project format and a searchable asset browser. Add
other supported editors, such as localization, as their workflows are verified.
Preserve operation provenance and make conflicts or unsupported edits visible.
Evaluate project import, undo and redo, and reusable presets as needs emerge.

Implementation status (2026-12-21): Milestone 1 (the Mod Creator) and
Milestone 2 (versioned projects, the Asset Browser, multi-asset editing,
localization editing, undo/redo, presets, conflict surfacing, and project
export) are implemented on `main`. Milestones 3 and 4 remain future work.
See [Workbench projects and the Asset Browser](workbench-projects.md) for the
implemented workflow and limits.

### 3. Character Studio with TWICE

Use [TWICE](https://github.com/Benthic-Systems/TWICE) as the rendering
foundation. TWICE is experimental: v0.1.0 accepts native Spine 3.8.99 skeleton
JSON only (binary `.skel` is not supported, and Spine 4.x is not targeted), and
no complete Spine runtime parity is claimed. Its
[compatibility statement](https://github.com/Benthic-Systems/TWICE/blob/v0.1.0/docs/compatibility.md)
lists the open limitations.

A MOON ANCHOR Studio adapter would handle game-specific loading and
deterministic animation layering. Pin an exact TWICE release and commit
(v0.1.0, `a7f68ad`) rather than a branch; if no release is published, pin the
commit SHA. Validate supported Spine formats, visual fidelity, and browser
behavior before making the integration a public feature.

Once the integration is validated, assess how Studio previews connect to
project edits. Only expose exportable character changes after the relevant
game-specific build path is verified.

### 4. Broader creative workflows

Evaluate richer asset previews, batch edits, project-level builds, and additional
asset types based on modder feedback. Character editing and asset replacement
can be explored as separate milestones with their own format support and tests.
No feature parity with FFR is assumed.

## Boundaries

- Keep game assets and extraction inputs local. Follow [SCOPE.md](../SCOPE.md)
  and TWICE's
  [distribution inventory](https://github.com/Benthic-Systems/TWICE/blob/v0.1.0/docs/distribution.md):
  TWICE is MIT-licensed, and game assets and game metadata stay out of public
  artifacts.
- Preserve the separation between authoring, building, and installation.
- Keep general renderer improvements in TWICE and game-specific adapters in
  MOON ANCHOR. Use a pinned release and a documented interface.
- Test with synthetic fixtures where possible. Use local compatibility checks
  for game-specific evidence and disclose unsupported behavior.
- Treat public Character Studio distribution and raw game-folder loading as
  separate decisions that each require explicit authorization; planning work
  does not authorize replacing the existing viewer or deploying Studio
  publicly.

## Open decisions

- Which desktop and browser experiences should share a project format?
- Which asset types and edits merit the next milestone after #97?
- How should projects handle changed game versions and unavailable local inputs?
- Which Character Studio changes can be exported safely through a verified
  game-specific pipeline?
- What local loading and licensing approach is suitable for a public Studio?

The [roadmap](../ROADMAP.md) remains the source for current priorities and
commitments.
