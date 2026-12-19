# Contributing to MOON ANCHOR

Thanks for your interest. MOON ANCHOR is local-first and declarative: mod
packages contain JSON descriptions, never executable code.

## Development setup

```powershell
python -B -m unittest discover -s tests
node tools/ap-planner/test-card-ledger-v2.cjs
```

## Rules

- The core package (`moonanchor/`) must stay stdlib-only.
- Never commit encryption keys, extracted game assets, decompiled scripts, or
  build caches. See `FRAMEWORK.md` for the full security rules.
- Validation and inspection must never execute mod content.
- New adapters must implement the versioned protocols in `moonanchor/contracts.py`
  and pass `check_codec_roundtrip` before edits are trusted. See
  `docs/adapter-authors.md` for the plugin API and optional conflict keys and
  change descriptions.

## Pull requests

- Keep changes focused and add tests for new behavior.
- Update `README.md`, `FRAMEWORK.md`, or the relevant guide under `docs/` when
  scope, operations, or plugin contracts change.
- Run the full test suite before submitting.