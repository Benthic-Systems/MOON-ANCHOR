# Release process

Releases are versioned `${major}.${minor}.${patch}` with git tags `vX.Y.Z`.
The package version is single-sourced from `moonanchor.__version__`; the
`pyproject.toml` build reads it dynamically.

## Release gates

Do not push a new release tag until these gates are resolved for that candidate. `v1.14.0` was published on 2026-12-28; changes merged to `main` after that publication remain source changes until a separately versioned release is authorized and published.

The live check runbook and evidence template live in
[docs/acceptance-record.md](acceptance-record.md).

1. **Distribution authorization:** `SCOPE.md` requires a supported route or
   written permission plus safe, authorized validation for Fate/EXTRA Record
   integration before public distribution. Status is recorded in `SCOPE.md`
   (confirmed for `v1.0.0` on 2026-12-19). That record is historical evidence; confirm applicable distribution authorization and safe validation for each release candidate before tagging.
2. **Verification:** the full Python suite and site/planner tests pass, and the
   live Record acceptance check status is recorded. Automated tests use
   synthetic fixtures and never modify an installed game.
3. **Clean release scope:** exclude retained planner reference material from
   release archives and check all packages for extracted game assets, keys,
   decompiled scripts, private paths and build caches. Core stays stdlib-only.
   Confirm distribution rights for each included runtime.
4. **Release notes:** `moonanchor.__version__`, `CHANGELOG.md` (new section
   at the top), `API.md`, `README.md`, and `SCOPE.md` agree on the version.

Publishing is disabled by default. The `publish` job only runs on a tag
push when the repository variable `RELEASE_AUTHORIZED` is `true` and uses the
GitHub environment `release`. The separate `pypi-publish` job runs only
after the GitHub Release succeeds, on a tag push when `PYPI_AUTHORIZED` is
`true`, and uses the protected GitHub environment `pypi`. Both variables are
unset by default. A `workflow_dispatch`
run on a branch is a non-publishing rehearsal: it verifies the package
version, runs the same tests, builds and verifies the wheel and sdist,
extracts release notes, and verifies `SHA256SUMS`, but never publishes. Before
setting a variable, configure the matching environment with required
reviewers. Set `RELEASE_AUTHORIZED=true` only after gates 1-4 are resolved,
and `PYPI_AUTHORIZED=true` only after the PyPI trusted publisher is configured
(see below). A tag push without the variables still runs all checks and
uploads the workflow artifacts, but does not create a GitHub Release or
publish to PyPI.

## Source archive scope

Git source archives omit `data/ap-planner` and `tools/ap-planner` through
`export-ignore`. These directories contain planner reference data and artwork
whose release distribution rights require separate confirmation. The Python
source distribution also prunes these directories. The files remain in the
repository checkout. The website build and deployment use the checkout and
are unchanged.

The exported source can build the Python package and Windows standalone.
The Windows builder includes version-matched libffi and OpenSSL notices from
`licenses/` and rejects unrecognized DLL hashes. CI uses CPython 3.12.16 from
Python standalone 20261201, verified against archive SHA-256
`952f83b16f7e8023bac5e1c48dba9e4c1b9a14d63341eb5433c05869093acb97`.
The libffi 3.8.2 license comes from the upstream v3.8.2 tag and the OpenSSL
3.5.10 license and copyright lines from the openssl-3.5.10 tag.

The Windows archive requires supported Windows 10 or 11 x64 and the official
Microsoft Visual C++ v14 x64 Redistributable, version 14.44.35211.0 or newer.
The PyInstaller spec leaves Windows API sets, UCRT and VC runtime files to
the target system. The builder checks for those filenames and Microsoft
version metadata. See [runtime guidance](../licenses/microsoft/REDISTRIBUTION.md).
A different Python distribution requires verification of its DLL versions,
provenance and notices. Test on a clean supported Windows system with the
official prerequisite installed and without Python before publication. Test
the missing-prerequisite experience separately. The build-host smoke test
cannot establish either result.
It does not contain the planner inputs needed for the website and planner
builds or their tests. Use an authorized full checkout for those checks.
GitHub-generated source archives follow the committed Git attributes.
This does not restrict repository access, affect clones, or change older
archives. Confirm repository visibility and distribution rights before any
publication. Preserve the license notices for material included in packages.

## Cut a release

1. Bump `__version__` in `moonanchor/__init__.py` and update the version
   references in `API.md`, `README.md`, `SCOPE.md`, and `CHANGELOG.md`.
   Keep the candidate and latest published stable versions distinct. Update
   the website version and its tests only after publication is authorized
   and the release is available. A website change on main triggers Pages.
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
  `windows-exe` artifact;
- verifies `SHA256SUMS` for the wheel and sdist, then, after the GitHub
  Release succeeds and when `PYPI_AUTHORIZED` is `true` and the `pypi`
  environment approves the deployment, publishes exactly that wheel and
  sdist to PyPI with Trusted Publishing.

When `RELEASE_AUTHORIZED` is `true` and the `release` environment approves the
deployment, the `publish` job creates the GitHub Release with those assets,
including `moonanchor-<version>-win64.zip`, the stable `moonanchor-win64.zip`
alias, and `SHA256SUMS-windows-exe` covering both names. The Windows archive
includes `moonanchor.exe`, project and Python license notices, bundled pinned `repak.exe` and its licenses, and
`QUICKSTART.txt`. Otherwise the artifacts remain available from the workflow
run only. PyPI publishing is optional and disabled by default; it is a
separate job with its own authorization that runs only after the GitHub
Release succeeds.

## PyPI trusted publishing (optional)

PyPI publishing is optional and off by default. When enabled, the
`pypi-publish` job uploads the same verified wheel and sdist used for the
GitHub Release, authenticated with PyPI Trusted Publishing (OpenID Connect)
instead of a stored API token. The job:

- runs only on a `v*` tag push after the GitHub Release job
  succeeds, never on `workflow_dispatch`;
- requires the repository variable `PYPI_AUTHORIZED` to be exactly `true`
  (and the GitHub Release gate, including `RELEASE_AUTHORIZED`, to pass);
- deploys through the protected GitHub environment `pypi`; configure required
  reviewers before enabling it;
- requests only `contents: read` and `id-token: write` permissions;
- downloads the `release-assets` artifact, verifies `SHA256SUMS`, then copies
  exactly one wheel and one sdist matching the release version into a clean
  `pypi-dist` directory; both selected files must be covered by the checksum
  manifest before `pypa/gh-action-pypi-publish` runs.

No PyPI token or password is stored in the repository.

### One-time setup (manual)

The workflow is repository-ready, but publishing stays disabled until the
environment and variable below are configured. Do this only when the project
is ready to publish to PyPI.

1. **Create the GitHub environment.** In the repository settings, create an
   environment named `pypi`. Add required reviewers and restrict deployment
   branches and tags to `v*` tags. Do not reuse the `release` environment:
   PyPI deployments should require their own approval.
2. **Configure the PyPI trusted publisher.** On PyPI, add a trusted publisher
   for the `moonanchor` project (or a pending publisher if the project does
   not exist yet) with:
   - owner: `Benthic-Systems`
   - repository: `MOON-ANCHOR`
   - workflow: `release.yml`
   - environment: `pypi`

   No API token is needed.
3. **Authorize the workflow.** Only after steps 1-2 and the release gates are
   complete, set the repository variable `PYPI_AUTHORIZED` to `true`
   (Settings > Secrets and variables > Actions > Variables). Leave it unset or
   `false` to keep PyPI publishing disabled. Because the PyPI job runs after
   the GitHub Release, `RELEASE_AUTHORIZED` and the `release` environment
   approval must also be in place.

To disable PyPI publishing again, delete `PYPI_AUTHORIZED` or set it to
`false`.

### Non-publishing rehearsal

A `workflow_dispatch` run of the Release workflow is the rehearsal. Because
both publishing jobs require a tag push, the rehearsal builds, tests, and verifies
the packages and uploads the release-assets and windows-exe workflow artifacts.
It skips GitHub Release publication and PyPI publication:

1. Run **Release** from the Actions tab against a branch (not a tag).
2. Confirm the `publish` and `pypi-publish` jobs are skipped.
3. Download the `release-assets` workflow artifact and run the same selection
   and checks locally:

   ```powershell
   python -B tools/verify_checksums.py release-assets --require "*.whl" --require "*.tar.gz"
   python -B tools/select_pypi_artifacts.py release-assets --version <version> --output pypi-dist
   python -m pip install twine
   python -m twine check (Get-ChildItem pypi-dist -File | ForEach-Object FullName)
   ```

   `pypi-dist` must contain exactly one wheel and one sdist; `twine check`
   validates the package metadata without contacting PyPI.

The rehearsal does not exercise the `pypi` environment approval, because
that only happens on an authorized tag push. Treat each authorized tag
push as a supervised production run.

## Historical release candidate and 1.0 gate

The following gate applied before tagging the final `1.0.0` release:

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
