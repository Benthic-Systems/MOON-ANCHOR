# Release process

Releases are versioned `${major}.${minor}.${patch}` with git tags `vX.Y.Z`.
The package version is single-sourced from `moonanchor.__version__`; the
`pyproject.toml` build reads it dynamically.

## Release gates

Do not push a release tag until these are resolved:

The live check runbook and evidence template live in
[docs/acceptance-record.md](acceptance-record.md).

1. **Distribution authorization:** `SCOPE.md` requires a supported route or
   written permission plus safe, authorized validation for Fate/EXTRA Record
   integration before public distribution. Status is recorded in `SCOPE.md`
   (confirmed for `v1.0.0` on 2026-12-19). Until authorization is recorded,
   the release workflow is repository-ready only and no public release tag
   should be pushed.
2. **Verification:** the full Python suite and site/planner tests pass, and the
   live Record acceptance check status is recorded. Automated tests use
   synthetic fixtures and never modify an installed game.
3. **Clean repository:** no encryption keys, extracted game assets, decompiled
   scripts, private paths, or build caches are committed. Core stays
   stdlib-only.
4. **Release notes:** `moonanchor.__version__`, `CHANGELOG.md` (new section
   at the top), `API.md`, `README.md`, and `SCOPE.md` agree on the version.

Publishing is disabled by default. The `publish` job only runs on a tag
push when the repository variable `RELEASE_AUTHORIZED` is `true` and uses the
GitHub environment `release`. A `workflow_dispatch` run on a branch is a
non-publishing rehearsal: it verifies the package version, runs the same tests,
builds and verifies the wheel and sdist, extracts release notes, and verifies
`SHA256SUMS`, but never publishes. Before setting the variable, configure `release` with
required reviewers. Set `RELEASE_AUTHORIZED=true` only after gates 1-4 are
resolved. A tag push without the variable still runs all checks and uploads
the workflow artifacts, but does not create a GitHub Release.

## Cut a release

1. Bump `__version__` in `moonanchor/__init__.py` and update the version
   references in `API.md`, `README.md`, `SCOPE.md`,
   `tools/website/landing.html`, and `CHANGELOG.md`.
2. Run the full checks:

   ```powershell
   python -B -m unittest discover -s tests
   node tools/website/test-site-build.cjs
   node tools/ap-planner/test-card-ledger-v2.cjs
   python -B tools/release_notes.py v<version>
   ```

3. Merge the version bump to `main`, then tag the merge commit and push the
   tag:

   ```powershell
   git tag -a v<version> -m "MOON ANCHOR v<version>"
   git push origin v<version>
   ```

The `Release` workflow in `.github/workflows/release.yml` then:

- verifies the tag matches `v` + `moonanchor.__version__`;
- runs the Python and site/planner test suites;
- builds an sdist and a pure-Python wheel with `python -m build` in an
  isolated environment;
- runs `tools/verify_wheel.py dist`, which installs the wheel into a fresh
  temporary virtual environment and checks the installed module path/version,
  the `moonanchor --version` console script, and sample validation (the PR
  test workflow also runs this wheel check on Linux, Windows, and macOS);
- runs `tools/verify_sdist.py dist`, which builds and installs the sdist into a
  fresh temporary virtual environment and checks the same installed CLI;
- verifies every `SHA256SUMS` entry and required artifact type with
  `tools/verify_checksums.py dist --require "*.whl" --require "*.tar.gz"`;
- extracts the release notes from `CHANGELOG.md` with
  `tools/release_notes.py`;
- writes `dist/SHA256SUMS` and uploads the wheel, sdist, checksums, and notes
  as workflow artifacts;
- fetches the pinned `repak` v0.2.3 Windows release with
  `tools/fetch_repak.py` (exact size and SHA-256 verified before extracting
  the executable, licenses, and readme), builds the optional Windows standalone
  executable archive in a separate Windows job with pinned PyInstaller and
  `--repak-dir`, runs it with `--verify-reproducible` (seeded
  `PYTHONHASHSEED`/`SOURCE_DATE_EPOCH`; repeated builds must be
  byte-identical), verifies its checksums, smoke-tests it without system
  Python with `--require-repak`, and uploads the archive as the
  `windows-exe` artifact.

When `RELEASE_AUTHORIZED` is `true` and the `release` environment approves the
deployment, the `publish` job creates the GitHub Release with those assets,
including `moonanchor-<version>-win64.zip`, the stable `moonanchor-win64.zip`
alias, and `SHA256SUMS-windows-exe` covering both names. The Windows archive
includes `moonanchor.exe`, bundled pinned `repak.exe` and licenses, and
`QUICKSTART.txt`. Otherwise the artifacts remain available from the workflow
run only. GitHub releases come first; PyPI publishing is not enabled yet.

## Release candidate and 1.0 gate

Before tagging the final `1.0.0` release:

1. resolve distribution authorization and complete the user-local live Record
   acceptance check, recording the result;
2. confirm the full CI matrix (Linux/Windows/macOS, Python 3.12 and 3.14), wheel
   package verification, and the AP planner suite are green;
3. update `docs/compatibility.md`, `API.md`, `FRAMEWORK.md`, `SCOPE.md`, and
   `CHANGELOG.md` for 1.0.0;
4. verify `API_VERSION = 1` compatibility tests and robustness/fuzz tests pass;
5. bump `__version__` to `1.0.0` and tag `v1.0.0` through the same gated
   release workflow (`RELEASE_AUTHORIZED` + protected `release`
   environment). Until the live check and authorization are resolved, keep
   alpha `0.x` versions and do not push a public release tag.

For `v1.0.0`, the live check passed (evidence in
[acceptance-record.md](acceptance-record.md)) and distribution authorization
was confirmed and recorded in [SCOPE.md](../SCOPE.md) on 2026-12-19.

Release-candidate validation runs from branch/CI builds without pushing a
`v*` tag, because version/tag validation currently accepts only final
`X.Y.Z` releases.

## Verify a release

Download the wheel and `SHA256SUMS` from the GitHub Release and verify the
hash (PowerShell):

```powershell
(Get-FileHash .\moonanchor-<version>-py3-none-any.whl -Algorithm SHA256).Hash.ToLower()
Select-String .\SHA256SUMS -Pattern 'moonanchor-<version>-py3-none-any.whl'
```

For the optional Windows executable, compare its hash with
`SHA256SUMS-windows-exe` (which covers both the versioned zip and the stable
`moonanchor-win64.zip` alias):

```powershell
(Get-FileHash .\moonanchor-<version>-win64.zip -Algorithm SHA256).Hash.ToLower()
Select-String .\SHA256SUMS-windows-exe -Pattern 'moonanchor-<version>-win64.zip'
(Get-FileHash .\moonanchor-win64.zip -Algorithm SHA256).Hash.ToLower()
Select-String .\SHA256SUMS-windows-exe -Pattern 'moonanchor-win64.zip'
```

Compare the values, then install into a virtual environment and create a
small self-contained sample to validate (no repository checkout required):

```powershell
python -m venv moonanchor-env
.\moonanchor-env\Scripts\python -m pip install .\moonanchor-<version>-py3-none-any.whl
.\moonanchor-env\Scripts\moonanchor --version
$sample = Join-Path $env:TEMP "moonanchor-release-check"
New-Item -ItemType Directory -Force -Path $sample | Out-Null
[IO.File]::WriteAllText(
  (Join-Path $sample "manifest.json"),
  '{"format_version":"1.0.0","id":"release-check","content":["item.json"]}'
)
[IO.File]::WriteAllText(
  (Join-Path $sample "item.json"),
  '{"title":"Release check","description":"Installed wheel works."}'
)
.\moonanchor-env\Scripts\moonanchor validate (Join-Path $sample "manifest.json")
```

Expected validation output: `Valid format 1.0.0; checked 1 content file(s)`.
The repository's `examples\lantern` sample is only available in a source
checkout; any valid manifest can be passed to `moonanchor validate` instead.

The same wheel installs on POSIX with `python3 -m venv`, `bin/python -m pip
install`, and `bin/moonanchor`. Running from a checkout without installing is
still supported via `python -B -m moonanchor`.
