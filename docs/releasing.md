# Release process

Releases are versioned `${major}.${minor}.${patch}` with git tags `vX.Y.Z`.
The package version is single-sourced from `moonanchor.__version__`; the
`pyproject.toml` build reads it dynamically.

## Release gates

Do not push a release tag until these are resolved:

1. **Distribution authorization:** `SCOPE.md` requires a supported route or
   written permission plus safe, authorized validation for Fate/EXTRA Record
   integration before public distribution. Until this is settled, the release
   workflow is repository-ready only and no public release tag should be
   pushed.
2. **Verification:** the full Python suite and AP planner tests pass, and the
   live Record acceptance check status is recorded. Automated tests use
   synthetic fixtures and never modify an installed game.
3. **Clean repository:** no encryption keys, extracted game assets, decompiled
   scripts, private paths, or build caches are committed. Core stays
   stdlib-only.
4. **Release notes:** `moonanchor.__version__`, `CHANGELOG.md` (new section
   at the top), `API.md`, `README.md`, and `SCOPE.md` agree on the version.

## Cut a release

1. Bump `__version__` in `moonanchor/__init__.py` and update the version
   references in `API.md`, `README.md`, `SCOPE.md`, and `CHANGELOG.md`.
2. Run the full checks:

   ```powershell
   python -B -m unittest discover -s tests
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
- runs the Python and planner test suites;
- builds an sdist and a pure-Python wheel with `python -m build` in an
  isolated environment;
- runs `tools/verify_wheel.py dist`, which installs the wheel into a fresh
  temporary virtual environment and checks the installed module path/version,
  the `moonanchor --version` console script, and sample validation (the PR
  test workflow also runs this wheel check on Linux and Windows);
- extracts the release notes from `CHANGELOG.md` with
  `tools/release_notes.py`;
- writes `dist/SHA256SUMS` and publishes the wheel, sdist, checksums, and
  notes as a GitHub Release.

PyPI publishing is not enabled yet; releases are published on GitHub first.

## Verify a release

Download the wheel and `SHA256SUMS` from the GitHub Release and verify the
hash (PowerShell):

```powershell
(Get-FileHash .\moonanchor-<version>-py3-none-any.whl -Algorithm SHA256).Hash.ToLower()
Select-String .\SHA256SUMS -Pattern 'moonanchor-<version>-py3-none-any.whl'
```

Compare the values, then install into a virtual environment:

```powershell
python -m venv moonanchor-env
.\moonanchor-env\Scripts\python -m pip install .\moonanchor-<version>-py3-none-any.whl
.\moonanchor-env\Scripts\moonanchor --version
.\moonanchor-env\Scripts\moonanchor validate examples\lantern\manifest.json
```

The same wheel installs on POSIX with `python3 -m venv`, `bin/python -m pip
install`, and `bin/moonanchor`. Running from a checkout without installing is
still supported via `python -B -m moonanchor`.
