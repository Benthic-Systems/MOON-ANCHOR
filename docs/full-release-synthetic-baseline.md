# Record compatibility baseline and full-release checklist

This checklist captures the reproducible synthetic baseline for issue [#113](https://github.com/Benthic-Systems/MOON-ANCHOR/issues/113). Run it from a clean checkout before comparing a future full-release installation. It uses generated fixture bytes and temporary directories only; it never needs game files, credentials, a GPU, or a running game.

## Current demo baseline

The profile and format claims below describe the documented Record demo layout only. They are not evidence that a later full release uses the same paths, package versions, or installation behavior. Keep demo results and full-release findings separate in any compatibility report.

| Surface | Current documented baseline | Existing synthetic coverage |
| --- | --- | --- |
| Profile | `Record/Binaries/Win64/Record-Win64-Shipping.exe` and `Record/Content/Paks/Record-WindowsNoEditor.pak` required; loose `Record/Content/Script.uep` optional | `tests/test_record_profile.py` builds a temporary profile with `make_install`; checks required files, optional archive, catalog/cache handling, and fingerprint |
| DataTable | UE4.27 cooked `.uasset` + `.uexp`; supported typed operations covered by generated package fixtures | `tests/test_record_codecs.py`, `tests/test_record_datatable.py`, `tests/test_record_operations.py`, and `tests/test_record_row_operations.py` |
| DataAsset | UE4.27 cooked `.uasset` + `.uexp`; one supported tagged-property export | `tests/test_record_data_asset.py` builds the package fixture in memory and checks decode, encode, and edit behavior |
| Localization | `.locres` version 2 and 3 | `tests/test_record_codecs.py`, `tests/test_record_locres_operations.py`, and `tests/test_record_locres_mutations.py` generate localization bytes |
| Optional opaque archive | MCPK container round-trip and opaque stored-entry replacement; no script parsing or payload compatibility claim | `tests/test_record_codecs.py` and `tests/test_record_mcpk_operations.py`; operation tests use generated MCPK bytes and temporary manifests/payloads |
| Pak packaging | Changed staged Record files are packed and validated as UE4.27/V11 at the Record mount point | `tests/test_record_patch_pak.py` uses a fake `repak` adapter; no external executable or game content is required |
| Install lifecycle | Dry-run writes nothing; apply, verify, uninstall, rollback and byte restoration use temporary roots | `tests/test_pipeline.py` and `tests/test_record_patch_pak_install.py`; pak install lifecycle uses synthetic pak bytes and a pinned fake adapter |

The existing user-local demo evidence is recorded separately in [acceptance-record.md](acceptance-record.md). It does not extend this synthetic baseline to the full release.

## Reproduce the synthetic baseline

Requirements: Python 3.12 or newer. From the repository root, run the relevant suites with:

```sh
python -B -m unittest \
  tests.test_record_profile \
  tests.test_record_codecs \
  tests.test_record_datatable \
  tests.test_record_operations \
  tests.test_record_row_operations \
  tests.test_record_data_asset \
  tests.test_record_locres_operations \
  tests.test_record_locres_mutations \
  tests.test_record_mcpk_operations \
  tests.test_record_patch_pak \
  tests.test_record_patch_pak_install \
  tests.test_pipeline
```

The cloud-provided baseline record at commit `27aca70e7c2e7952cb7de60de83eee314bfc15dc` reports 298 tests: 292 passed and 6 skipped. Preserve that as the recorded baseline result.

The separate Windows run on the integrated #112/#113 copy ran the same 12 suites: 298 tests, 291 passed and 7 skipped. Its skips were Windows link privilege limits, POSIX-only hard-link/FIFO cases, and a reserved filename case unavailable on Windows. This local result does not replace the cloud-provided baseline count. Fixtures are made under each test's temporary directory or in memory, then discarded. Packaging tests stub `repak` calls. No test command in this checklist opens the game or reads an installed copy.

## Synthetic fixture shape and checkpoints

For an independent review or future fixture refresh, retain this logical fixture inventory. Tests build equivalent structures in memory or under temporary directories; these are structural descriptions, not real Record assets:

```text
temporary-root/
  game/
    Record/Binaries/Win64/Record-Win64-Shipping.exe  # synthetic marker bytes
    Record/Content/Paks/Record-WindowsNoEditor.pak   # synthetic marker bytes
    Record/Content/Script.uep                        # optional generated MCPK bytes
    Record/Content/Test/DT_Synthetic.uasset          # generated package fixture
    Record/Content/Test/DT_Synthetic.uexp            # generated package fixture
    Record/Content/Test/DA_Synthetic.uasset          # generated package fixture
    Record/Content/Test/DA_Synthetic.uexp            # generated package fixture
    Record/Content/Localization/Game/en/Game.locres  # generated v2 or v3 bytes
  cache/                                              # outside game/
  state/                                              # temporary install records/backups
  stage/                                              # generated changed files only
  output/synthetic_P.pak                              # fake repak output in unit tests
```

The fixture checkpoints are:

1. Construct the profile and verify that the executable and base pak are required, while `Script.uep` is optional and opt-in. Keep cache and state outside `game/`.
2. Decode and no-op encode the generated DataTable, DataAsset, and LocRes fixtures. Confirm their codecs preserve the fixture's supported wire data; test unsupported shapes as rejected cases in their existing suites.
3. Decode and no-op encode the generated MCPK fixture. Replace one existing entry using generated opaque payload bytes and pinned expected size/hash. Verify untouched entry bytes and metadata remain as specified by the operation tests. Treat success as container behavior only.
4. Build a stage from changed synthetic targets, then package it with the fake `repak` adapter. Check mount point, pak version, and changed-file listing through the existing verification assertions.
5. Snapshot the regular-file paths and contents in the temporary game root. Confirm install planning is dry-run and changes neither that snapshot nor the state directory. Apply and verify the synthetic install; uninstall; compare the complete regular-file path/content snapshot byte-for-byte with the original. This check does not compare directory metadata or empty directories.
6. Exercise failure/rollback and existing destination cases through `tests/test_pipeline.py` and `tests/test_record_patch_pak_install.py`; do not infer replacement safety from successful new-pak creation alone.

## Full-release follow-up after release and owner authorization

Do not mark the full release supported until an authorized local copy is available and evidence is collected. Then record the observed values alongside (not in place of) the demo baseline:

- Exact executable, pak, loose archive, and asset paths; file sizes and hashes may be recorded locally, but do not commit game bytes, keys, or proprietary listings.
- Engine/package version evidence for representative DataTable and DataAsset samples, including companion-file shape and any codec rejection.
- LocRes version and sample round-trip result.
- Whether `Script.uep` exists and whether its container shape is accepted; do not treat opaque entry replacement as script compatibility.
- Packaging mount point/version and whether the game loads a synthetic patch pak.
- Dry-run plan, apply/verify result, transaction/rollback behavior, uninstall result, and byte-exact restoration hashes for every touched file.
- Regressions, unknowns, the exact test command and commit, and an independent review result.

Keep the game closed for install/uninstall checks. Use a disposable, owner-authorized copy and explicit backup/restore evidence. Do not use runtime injection or arbitrary script execution. If a full-release observation differs, update the profile, compatibility matrix, and tests only for behavior established by that evidence.
