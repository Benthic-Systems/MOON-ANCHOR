# Record live acceptance runbook

This runbook records the explicit user-local in-game check for a Record patch
pak. Automated tests use synthetic fixtures only and never modify an installed
game. Run these steps only on your own machine, with a game copy you are
authorized to test, and keep the game closed while applying or uninstalling.

## Preconditions

- Distribution authorization status is recorded separately per
  [SCOPE.md](../SCOPE.md) before any public release.
- The game is closed before packaging, installing, or uninstalling.
- The manifest and target values have been reviewed; record the exact table,
  row, property, and old to new value below.
- A recent backup or a known-restorable copy of the game install exists.
- `repak` is available through `--repak`, `MOONANCHOR_REPAK`, or `PATH`.
- The patch pak will be installed only as a new
  `Record/Content/Paks/<mod_id>_P.pak` file. Nothing overwrites existing game
  files.

## Prepared target

For the current Record demo acceptance check:

| Field | Value |
| --- | --- |
| Manifest id | `live-draw-eight` |
| Target asset | `Record/Content/Record/Data/NewBattle/DT_BattleDefine.uasset` |
| Row | `DrawNumber` |
| Property | `Value` |
| Change | `"5"` to `"8"` |
| Expected in-game result | A new game starts with an 8-card draw |

## Steps

1. Confirm the game is closed and the manifest above matches the reviewed
   target.
2. Build the staged patch pak and verify its hash:

   ```powershell
   python -B -m moonanchor build <manifest.json> --stage <empty-stage-dir>
   python -B -m moonanchor package <empty-stage-dir> --output <mod.pak> --repak <repak.exe>
   Get-FileHash .\<mod.pak> -Algorithm SHA256
   ```

   For a prepared patch pak, skip the build/package commands and start with the
   hash.
3. Review the dry-run plan. Apply only after confirming the exact new pak path,
   game root, and state directory:

   ```powershell
   python -B -m moonanchor install-pak <mod.pak> --mod-id live-draw-eight
   python -B -m moonanchor install-pak <mod.pak> --mod-id live-draw-eight --apply
   ```

   If the running-game guard refuses apply, exit the game before retrying.
4. Verify installation records and file integrity:

   ```powershell
   python -B -m moonanchor status live-draw-eight
   ```
5. Launch the game and confirm the expected in-game result. Record whether the
   result appeared, including a screenshot or short note if useful.
6. Exit the game completely.
7. Uninstall through the same explicit flow and verify restoration:

   ```powershell
   python -B -m moonanchor uninstall live-draw-eight
   python -B -m moonanchor uninstall live-draw-eight --apply
   python -B -m moonanchor list
   ```

   `list` must not show the mod id, and the new `_P.pak` file must be absent.
   Any original file hashes recorded before installation must match after
   restoration.
8. Record the result in an issue or release evidence block (do not commit
   private local paths).

## Evidence template

```text
Live Record acceptance check
- Date/time:
- Repository commit:
- Python version:
- repak version:
- Manifest id / SHA-256:
- Target table / row / property / old -> new:
- Pak SHA-256 / size:
- Install dry-run reviewed: yes/no
- Install apply result:
- status result:
- In-game result visible: yes/no (notes)
- Uninstall apply result:
- Restoration verified: yes/no
- Reviewer/user confirmation:
```
