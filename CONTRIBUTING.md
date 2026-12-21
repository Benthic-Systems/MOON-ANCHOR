# Contributing to MOON ANCHOR

Thanks for your interest. MOON ANCHOR is local-first and declarative: mod
packages contain JSON descriptions, never executable code.

## Development setup

```powershell
python -B -m unittest discover -s tests
node tools/website/test-site-build.cjs
node tools/ap-planner/test-card-ledger-v2.cjs
```

## Rules

- The core package (`moonanchor/`) must stay stdlib-only.
- Never commit encryption keys, extracted game assets, decompiled scripts, or
  build caches. See `FRAMEWORK.md` for the full security rules.
- Validation and inspection must never execute mod content.
- New adapters must implement the versioned protocols in `moonanchor/contracts.py`
  and pass `check_codec_roundtrip` before edits are trusted.

## Pull requests

- Keep changes focused and add tests for new behavior.
- Update `README.md`, `docs/`, `ROADMAP.md`, `tools/website/SITE.md`,
  `tools/ap-planner/ROADMAP.md`, `SCOPE.md`, or `FRAMEWORK.md` when scope or
  priorities change.
- Run the full test suite and site/planner tests, and preview release notes with
  `python -B tools/release_notes.py v<version>` before tagging a release (see
  [docs/releasing.md](docs/releasing.md)).