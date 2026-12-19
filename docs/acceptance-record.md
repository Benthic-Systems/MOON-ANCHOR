# Record live acceptance runbook

This runbook records the explicit user-local in-game check for a Record patch
pak. Automated tests use synthetic fixtures only and never modify an installed
game. Run these steps only on your own machine, with a game copy you are
authorized to test, and keep the game closed while applying or uninstalling.

## Preconditions

- Distribution authorization status is recorded in [SCOPE.md](../SCOPE.md)
  (confirmed for `v1.0.0` on 2026-12-19) before any public release.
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
| Manifest id | `live-caution-logo` |
| Target asset | `Record/Content/Record/UI/UMG/Common/GameFlow/GameFlowTitle/TitleLogo/DT_TitleLogoData.uasset` |
| Row | `Caution` |
| Property | `JapaneseOnly_20_C66EEEE24726B49964415B8C56D19E70` |
| Change | `true` to `false` |
| Expected in-game result | The CAUTION startup logo screen appears in the startup/title logo sequence for non-Japanese runs |

The title-flow logo table is consumed by the startup `WBP_TitleLogoWindow`
widget and gives a static visual confirmation without depending on gameplay
progression. An earlier `live-draw-eight` probe changed
`DT_BattleDefine.DrawNumber.Value` from `"5"` to `"8"`; it applied and
uninstalled cleanly, but the prologue uses a scripted three-card hand, so the
change was not visibly exercised there.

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
   python -B -m moonanchor install-pak <mod.pak> --mod-id live-caution-logo
   python -B -m moonanchor install-pak <mod.pak> --mod-id live-caution-logo --apply
   ```

   If the running-game guard refuses apply, exit the game before retrying.
4. Verify installation records and file integrity:

   ```powershell
   python -B -m moonanchor status live-caution-logo
   ```
5. Launch the game and confirm the expected in-game result. Record whether the
   result appeared, including a screenshot or short note if useful.
6. Exit the game completely.
7. Uninstall through the same explicit flow and verify restoration:

   ```powershell
   python -B -m moonanchor uninstall live-caution-logo
   python -B -m moonanchor uninstall live-caution-logo --apply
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

## Completed check

2026-12-19 — user-local Fate/EXTRA Record demo live check:

- Repository commit: `5ccb1da` (moonanchor `0.20.0`)
- Python: 3.14.8; repak: 0.2.3
- Manifest id: `live-caution-logo`
- Target: `Record/Content/Record/UI/UMG/Common/GameFlow/GameFlowTitle/TitleLogo/DT_TitleLogoData.uasset`, row `Caution`, property `JapaneseOnly_20_C66EEEE24726B49964415B8C56D19E70`, `true` -> `false`
- Pak: SHA-256 `3def0209bc447939eece60a0f049fb4a4c1c25d23226fc421e08d2f8523890d0`, 3,180 bytes
- Install dry-run reviewed and applied: `Installed live-caution-logo: 1 file(s)`
- `status live-caution-logo`: `Verified install live-caution-logo: 1 file(s); backups: 0 file(s), 0 bytes`
- In-game result: user confirmed the CAUTION logo warning screen appeared in the startup logo sequence
- Uninstall: `Uninstalled live-caution-logo: 1 file(s)` after the game exited
- Restoration: `list` reported 0 installed mods; `Record/Content/Paks` contained only the original `Record-WindowsNoEditor.pak` with unchanged size and timestamp
- Reviewer/user confirmation: user confirmed the in-game result, game exit, and restoration

The live check confirms patch-pak loading, DataTable override, file/state
verification, and clean uninstall in the retail demo. Distribution
authorization is recorded in [SCOPE.md](../SCOPE.md) (confirmed for `v1.0.0`
on 2026-12-19).
