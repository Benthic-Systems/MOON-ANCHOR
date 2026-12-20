# MCPK / Script.uep editing trust and compatibility decision

Status: **Option B approved by the project owner on 2026-12-19** -
container-level opaque entry replacement only, with payload size changes
allowed and optional `raw_size`. No typed MCPK operations, manifest fields, or
MCPK codec changes are implemented yet; the remaining approval gates below
still block them. The explicit loose-file `Script.uep` target/install route
prototype is implemented separately and does not parse MCPK entries. The
framework currently supports MCPK container round-trip only and keeps script
editing explicitly unsupported until a release ships typed operations.

## Decision summary

Approved: **Option B - container-level opaque entry replacement only**, with
the strict validation, conflict, payload, and approval gates described below,
including payload size changes with optional `raw_size`. **Option C -
script/bytecode editing** is rejected because it does not fit the current
declarative, data-only safety model. **Option A - status quo** remains the
effective behavior until Option B passes the remaining gates and ships.

## Current state

- `McpkCodec` (codec id `record.mcpk`) decodes and re-encodes the
  `Script.uep` MCPK container losslessly. It is used for no-op round-trip
  verification; there are no MCPK operation handlers.
- The container has a 24-byte header (`MCPK` magic, two 32-bit tags,
  directory-table offset, file-table offset, data start), directory records
  (`dir_hash`, file-table byte offset, file count), file records
  (`name_hash`, data offset, stored size, `raw_size`), and a data region
  containing opaque stored payloads.
- Container identities are 32-bit hashes only. There are no readable script
  names, engine/script version fields, compression or encryption metadata,
  checksums, or signatures in the container.
- Stored payloads are opaque. Compression, encryption, Python bytecode
  semantics, and engine compatibility are outside the codec. `raw_size` is
  preserved as an unvalidated 32-bit value; `stored_size` equals the stored
  byte length.
- The codec currently accepts and preserves duplicate `dir_hash` or
  `name_hash` records (lookup returns the first match) and does not impose
  explicit entry-count or total-archive caps beyond 32-bit field bounds.
- `raw.replace_asset` / `record.raw` can replace an entirely uninterpreted
  asset bundle from manifest 1.2.0 verified payloads, but it does not parse
  MCPK and is not a typed script operation.
- `Script.uep` is required for Record profile detection, but it is not part
  of the default `repak`-backed asset catalog/source. An explicit opt-in
  (`RecordProfile.asset_source(include_script_archive=True)` /
  `ScriptArchiveAssetSource` / CLI `--script-archive`) now exposes the loose
  `Record/Content/Script.uep` file as a read-only single-file build target
  with bounded, link-rejecting regular-file reads. Its staged output installs
  as a loose file through the generic staged-build installer with backup and
  restore; Record patch-pak packaging rejects that target because pak override
  of the loose `Script.uep` in the engine is unverified and not relied on.
  Only synthetic fixtures exercise this route so far; no live in-game
  `Script.uep` modification has been performed.

## Trust and compatibility questions

1. **Does mutating a game-loaded script container belong in the declarative
   safety model?** Mod content is data, not executed code, and the framework
   never runs mod scripts. However, `Script.uep` is loaded by the game;
   altering it can change behavior or crash the game even when all container
   checks pass.
2. **What can be validated?** Only container structure (header, offsets,
   tables, range tiling, sizes, identifiers). Script payloads may be
   compressed or encrypted and are opaque, so the framework cannot verify
   script syntax, bytecode, compression, raw-size semantics, or game-version
   compatibility.
3. **How would an edit reach the game?** A build target must be supplied by
   the asset source, staged, packaged, installed through an approved apply
   path, and restored on uninstall. For `Script.uep` this route is not
   currently demonstrated.
4. **How is an entry identified safely?** Only by `(dir_hash, name_hash)`
   pairs of unsigned 32-bit integers. Ambiguous duplicate identifiers must
   fail closed for typed edits.
5. **Secrets and decompiled content:** no encryption keys, extracted game
   assets, or decompiled scripts may be committed or embedded. Payload bytes
   remain opaque data.

## Options considered

### Option A - keep script editing unsupported (status quo)

Keep `McpkCodec` as a round-trip-only container codec and leave the deferred
note in `docs/operation-expansion-design.md`. No new operations, no new
install path, and no new compatibility promises.

- Pros: smallest risk; no unverified engine install path; no change to the
  safety model or release surface.
- Cons: authors cannot make targeted container-level changes even where a
  script payload is already prepared outside the framework.

### Option B - container-level opaque entry replacement (approved; gated)

Add one typed operation, tentatively `mcpk.replace_entry` (codec
`record.mcpk`), that replaces the opaque stored payload of one existing
entry selected by `(dir_hash, name_hash)` with bytes from a manifest 1.2.0
verified payload. It does not decompile, compile, parse, or interpret script
payloads.

Approved semantics:

- **Target:** exactly one bundle file named `Script.uep`; validated asset
  target. No other bundle members.
- **Parameters:** required unsigned 32-bit `dir_hash` and `name_hash`,
  required manifest-declared `payload` path, and optional unsigned 32-bit
  `raw_size`. Omitting `raw_size` preserves the existing value; supplying
  it updates the stored metadata. Inline payload bytes, base64, and
  handler-side filesystem reads are rejected.
- **Selection:** the pair must match exactly one existing file record. No
  match, or multiple matches across/within directories (including duplicate
  `dir_hash`/directory or duplicate `name_hash` in the selected directory),
  is an error. Selection never guesses by first match.
- **Mutation:** only the selected entry's stored bytes, `stored_size`, and
  optional `raw_size` change. Directory hashes, name hashes, entry count,
  directory count, header tags, archive ordering, and every untouched
  entry's payload bytes are preserved. If the payload length changes, table
  offsets are recomputed deterministically by the codec; untouched payload
  bytes stay verbatim. Replacing bytes with identical bytes is a no-op
  returning the original value.
- **Limits:** inherited manifest 1.2.0 payload limits (1-32 files, 64 MiB
  per file, 128 MiB total, safe manifest-relative paths, lowercase SHA-256);
  explicit bounds on directory/file counts and archive size must be chosen
  and enforced before implementation.
- **Payload transport:** implement `OperationPayloadHandler`
  (`apply_with_payloads`); build and preflight verify each payload's bounded
  regular-file read, exact size, and SHA-256 before applying. Direct
  `apply()` calls without pipeline-verified payloads fail closed. Payload
  bytes are data only and never parsed or rendered.
- **Conflict and codec rules:** use the existing conflicting-codec rejection
  so `record.mcpk` cannot mix with `record.raw` or any other codec on the
  same target. Conflict location is `mcpk entry <dir_hash>:<name_hash>`;
  distinct entries may be edited in one manifest and are applied in manifest
  order. Structural operations (add/remove/reorder entries or directories,
  header/tag edits) are out of scope and must not be accepted.
- **Diagnostics:** `describe_change` reports the directory/name hashes, the
  affected entry count (always one), old/new stored sizes, whether
  `raw_size` changed, and total archive byte size change. It must not claim
  script or engine compatibility.

Strict container validation for typed use:

- Reuse the current canonical checks: 24-byte header, `MCPK` magic, valid
  table offsets/alignment, exact non-overlapping tiling of the file table and
  data region, bounded 32-bit fields, and no trailing bytes.
- For typed operations additionally reject ambiguous duplicate identifiers,
  unsupported bundle shapes, invalid/over-limit replacement payload sizes,
  and any structural mismatch instead of attempting repair.
- Keep `McpkCodec`'s existing round-trip acceptance of containers that
  typed operations reject as ambiguous; tightening decode would be a separate
  compatibility decision.

Compatibility and install route (gate 2 complete for the loose-file path):

The decided route is the explicit opt-in `ScriptArchiveAssetSource` /
`RecordProfile.asset_source(include_script_archive=True)` / CLI
`--script-archive` read-only target plus the generic staged-build loose-file
installer with backup/restore. Patch-pak packaging rejects the
`Record/Content/Script.uep` target because engine pak-override behavior is
unverified and not relied on. Synthetic tests cover the route end to end;
they never touch a real game. Live verification remains user-local and
explicitly opt-in, with the game closed during apply/uninstall.

- Pros: preserves untouched script entries byte-for-byte, avoids forcing
  whole-file replacement or external repacking, gives clear entry-level
  conflicts and diagnostics, and keeps script bytes opaque.
- Cons: still mutates a game-loaded script container; payload validity and
  engine compatibility cannot be checked; opens a new build/install surface
  for `Script.uep`.

### Option C - script/bytecode-level editing (rejected)

Decompile, patch, compile, or import script modules by name, or interpret
compressed/encrypted payload semantics.

This is rejected under the current scope: it requires script/bytecode format
knowledge and potentially keys, conflicts with the no-decompiled-scripts and
no-keys rules, and would turn the framework into a script toolchain rather
than a declarative data modding framework. Reconsidering it requires a
separate explicit scope change.

## Approval gates

Option B does not start implementation until all of these are recorded:

1. **Complete (2026-12-19):** Project owner explicitly approved Option B and
   the semantics above, including allowed payload size changes and optional
   `raw_size`.
2. **Complete (2026-12-19, prototype):** the `Script.uep` target route is
   decided as the explicit loose-file opt-in source plus generic loose-file
   staged install with backup/restore; synthetic coverage exists for
   opt-in reads, build/preflight/stage, install/verify/uninstall restore, and
   patch-pak rejection. Engine-level live behavior remains unverified, and
   patch-pak override is not used.
3. Container validation bounds (entry counts, archive sizes, duplicate
   handling) are fixed in the design and covered by synthetic, malformed, and
   mutation tests.
4. Docs are updated explicitly for the trust boundary: opaque payloads, no
   script execution, no structural/engine-version validation, no conflict
   merging, and unverified compatibility.
5. Release follows the normal gate (feature branch, PR, CI, merge, tag,
   protected release approval, verification) with user-local live acceptance
   where applicable.

If any gate is unmet, the effective behavior remains Option A and the
deferred note stands. Deferred items must never be enabled implicitly by
accepting unknown operation names or arbitrary params.

## Open questions for the project owner

1. Should entry selection additionally require a matching expected size or
   digest to guard against stale hash pairs?
